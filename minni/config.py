"""Per-instance configuration for Minni.

Configuration law (charter + ROADMAP M-00): endpoints, model names,
and thresholds enter the system ONLY through a TOML data file and
environment overrides. Nothing is hardcoded. A missing or malformed
config raises :class:`ConfigError` with a clear message — Minni never
silently invents an endpoint.

Search order for the config file:
  1. an explicit ``path`` argument to :func:`load_config`,
  2. the ``MINNI_CONFIG`` environment variable,
  3. ``./minni.toml`` in the current working directory.

Environment overrides (applied after the file, always win):
  MINNI_LIGHT_ENDPOINT, MINNI_LIGHT_MODEL,
  MINNI_HEAVY_ENDPOINT, MINNI_HEAVY_MODEL,
  MINNI_EMBEDDINGS_ENDPOINT, MINNI_EMBEDDINGS_MODEL,
  MINNI_STORE_PATH,
  MINNI_CHORES_REFRESH_EVERY_MESSAGES, MINNI_CHORES_REFRESH_TAIL_TOKENS,
  MINNI_CHORES_WAKEUP_DIGEST_COUNT,
  MINNI_RETRIEVAL_PER_SIGNAL_DEPTH, MINNI_RETRIEVAL_RRF_K,
  MINNI_RETRIEVAL_FUSED_CHUNKS, MINNI_RETRIEVAL_FUSED_SUMMARIES,
  MINNI_ROUTER_LIGHT_CONTEXT_BUDGET_TOKENS,
  MINNI_ROUTER_GREY_ZONE_LOW, MINNI_ROUTER_GREY_ZONE_HIGH,
  MINNI_ROUTER_CLASSIFIER_ENABLED, MINNI_ROUTER_GREY_ZONE_DEFAULT,
  MINNI_TIERB_ENABLED, MINNI_TIERB_ENV_FILE,
  MINNI_TIERB_RESULT_DEPTH.

Required (no defaults exist, by design): ``tiers.light.endpoint``,
``tiers.light.model``, ``tiers.heavy.endpoint``, ``tiers.heavy.model``,
``embeddings.endpoint``, ``embeddings.model``, ``store.path``.
Optional numeric tuning keys carry the ROADMAP section 2 defaults.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlparse

logger = logging.getLogger("minni.config")


class ConfigError(Exception):
    """Raised when configuration is missing, malformed, or invalid."""


@dataclass(frozen=True)
class TierConfig:
    """One serving tier: an OpenAI-compatible endpoint and a model."""

    endpoint: str
    model: str


@dataclass(frozen=True)
class EmbeddingsConfig:
    """The embedding endpoint and model used by retrieval."""

    endpoint: str
    model: str


@dataclass(frozen=True)
class StoreConfig:
    """The SQLite store location for this instance."""

    path: str


@dataclass(frozen=True)
class ChoresConfig:
    """Memory-chore cadence (ROADMAP section 2.2 defaults)."""

    refresh_every_messages: int = 12
    refresh_tail_tokens: int = 6000
    wakeup_digest_count: int = 5


@dataclass(frozen=True)
class RetrievalConfig:
    """Fused-retrieval depth (ROADMAP section 2.3 defaults)."""

    per_signal_depth: int = 50
    rrf_k: int = 60
    fused_chunks: int = 8
    fused_summaries: int = 3


@dataclass(frozen=True)
class RouterConfig:
    """Router thresholds (charter section 3; values are per-instance)."""

    light_context_budget_tokens: int = 24000
    grey_zone_low: float = 0.35
    grey_zone_high: float = 0.65
    classifier_enabled: bool = True
    grey_zone_default: str = "light"


@dataclass(frozen=True)
class TierBConfig:
    """Tier B door (M-06): the read-only Bifröst adapter's config.

    ``enabled`` defaults to False — the door is closed unless an
    instance opens it. When enabled, ``env_file`` is required: it
    names the machine-local env file the live adapter sources at
    runtime for the Bifröst base URL and its scoped READ-ONLY token
    (keys SECOND_BRAIN_URL / SECOND_BRAIN_READ_TOKEN). The token
    itself never lives in Minni config, code, or logs. ``result_depth``
    caps how many Tier B hits one search may contribute pre-fusion.
    """

    enabled: bool = False
    env_file: str = ""
    result_depth: int = 50


@dataclass(frozen=True)
class Config:
    """The fully resolved, validated configuration for one instance."""

    light: TierConfig
    heavy: TierConfig
    embeddings: EmbeddingsConfig
    store: StoreConfig
    chores: ChoresConfig = field(default_factory=ChoresConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    router: RouterConfig = field(default_factory=RouterConfig)
    tierb: TierBConfig = field(default_factory=TierBConfig)
    source_path: Optional[str] = None

    def tier_table(self) -> dict[str, dict[str, str]]:
        """Return the resolved tier table (light/heavy/embeddings)."""
        return {
            "light": {"endpoint": self.light.endpoint,
                      "model": self.light.model},
            "heavy": {"endpoint": self.heavy.endpoint,
                      "model": self.heavy.model},
            "embeddings": {"endpoint": self.embeddings.endpoint,
                           "model": self.embeddings.model},
        }


def _require_str(table: Mapping, key: str, where: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            f"config: '{where}.{key}' is required and must be a "
            f"non-empty string (got {value!r}); Minni never invents "
            f"endpoints or model names — set it in the TOML file or "
            f"the matching MINNI_* environment variable"
        )
    return value.strip()


def _check_endpoint(value: str, where: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(
            f"config: '{where}' must be an http(s) URL with a host, "
            f"got {value!r}"
        )
    return value


def _opt_int(table: Mapping, key: str, default: int, where: str) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(
            f"config: '{where}.{key}' must be a positive integer, "
            f"got {value!r}"
        )
    return value


def _opt_float(table: Mapping, key: str, default: float,
               where: str) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(
            f"config: '{where}.{key}' must be a number, got {value!r}"
        )
    return float(value)


def _env_int(env: Mapping[str, str], name: str, current: int) -> int:
    raw = env.get(name)
    if raw is None or raw == "":
        return current
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(
            f"config: environment variable {name} must be an integer, "
            f"got {raw!r}"
        ) from None
    if value <= 0:
        raise ConfigError(
            f"config: environment variable {name} must be positive, "
            f"got {value}"
        )
    return value


def _env_float(env: Mapping[str, str], name: str, current: float) -> float:
    raw = env.get(name)
    if raw is None or raw == "":
        return current
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(
            f"config: environment variable {name} must be a number, "
            f"got {raw!r}"
        ) from None


def _env_bool(env: Mapping[str, str], name: str, current: bool) -> bool:
    raw = env.get(name)
    if raw is None or raw == "":
        return current
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise ConfigError(
        f"config: environment variable {name} must be a boolean "
        f"(true/false), got {raw!r}"
    )


def _env_str(env: Mapping[str, str], name: str, current: str) -> str:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return current
    return raw.strip()


def find_config_path(explicit: Optional[str] = None,
                     env: Optional[Mapping[str, str]] = None) -> Path:
    """Resolve which config file to load, or raise ConfigError."""
    env = os.environ if env is None else env
    if explicit:
        return Path(explicit)
    from_env = env.get("MINNI_CONFIG")
    if from_env:
        return Path(from_env)
    return Path.cwd() / "minni.toml"


def load_config(path: Optional[str] = None,
                env: Optional[Mapping[str, str]] = None) -> Config:
    """Load, override, and validate the configuration.

    Raises ConfigError with a clear message when the file is missing,
    malformed, or fails validation. Never falls back to an invented
    endpoint.
    """
    env = os.environ if env is None else env
    cfg_path = find_config_path(path, env)
    if not cfg_path.is_file():
        raise ConfigError(
            f"config: no configuration file found at {cfg_path}. "
            f"Copy minni.toml.example to minni.toml and fill in your "
            f"endpoints, or set MINNI_CONFIG to a config file path. "
            f"Minni never invents endpoints."
        )
    try:
        with cfg_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            f"config: {cfg_path} is not valid TOML: {exc}"
        ) from exc
    except OSError as exc:
        raise ConfigError(
            f"config: cannot read {cfg_path}: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config: {cfg_path} must contain TOML tables")

    tiers = raw.get("tiers")
    if not isinstance(tiers, dict):
        raise ConfigError(
            "config: missing [tiers] table with [tiers.light] and "
            "[tiers.heavy] sections"
        )
    light_raw = tiers.get("light")
    heavy_raw = tiers.get("heavy")
    if not isinstance(light_raw, dict) or not isinstance(heavy_raw, dict):
        raise ConfigError(
            "config: [tiers] must contain [tiers.light] and "
            "[tiers.heavy] tables, each with endpoint and model"
        )
    emb_raw = raw.get("embeddings")
    if not isinstance(emb_raw, dict):
        raise ConfigError(
            "config: missing [embeddings] table with endpoint and model"
        )
    store_raw = raw.get("store")
    if not isinstance(store_raw, dict):
        raise ConfigError("config: missing [store] table with path")
    chores_raw = raw.get("chores", {})
    retrieval_raw = raw.get("retrieval", {})
    router_raw = raw.get("router", {})
    tierb_raw = raw.get("tierb", {})
    for name, table in (("chores", chores_raw),
                        ("retrieval", retrieval_raw),
                        ("router", router_raw),
                        ("tierb", tierb_raw)):
        if not isinstance(table, dict):
            raise ConfigError(f"config: [{name}] must be a TOML table")

    light = TierConfig(
        endpoint=_check_endpoint(
            _env_str(env, "MINNI_LIGHT_ENDPOINT",
                     _require_str(light_raw, "endpoint", "tiers.light")),
            "tiers.light.endpoint"),
        model=_env_str(env, "MINNI_LIGHT_MODEL",
                       _require_str(light_raw, "model", "tiers.light")),
    )
    heavy = TierConfig(
        endpoint=_check_endpoint(
            _env_str(env, "MINNI_HEAVY_ENDPOINT",
                     _require_str(heavy_raw, "endpoint", "tiers.heavy")),
            "tiers.heavy.endpoint"),
        model=_env_str(env, "MINNI_HEAVY_MODEL",
                       _require_str(heavy_raw, "model", "tiers.heavy")),
    )
    embeddings = EmbeddingsConfig(
        endpoint=_check_endpoint(
            _env_str(env, "MINNI_EMBEDDINGS_ENDPOINT",
                     _require_str(emb_raw, "endpoint", "embeddings")),
            "embeddings.endpoint"),
        model=_env_str(env, "MINNI_EMBEDDINGS_MODEL",
                       _require_str(emb_raw, "model", "embeddings")),
    )
    store = StoreConfig(path=_env_str(
        env, "MINNI_STORE_PATH", _require_str(store_raw, "path", "store")))

    chores = ChoresConfig(
        refresh_every_messages=_env_int(
            env, "MINNI_CHORES_REFRESH_EVERY_MESSAGES",
            _opt_int(chores_raw, "refresh_every_messages",
                     ChoresConfig.refresh_every_messages, "chores")),
        refresh_tail_tokens=_env_int(
            env, "MINNI_CHORES_REFRESH_TAIL_TOKENS",
            _opt_int(chores_raw, "refresh_tail_tokens",
                     ChoresConfig.refresh_tail_tokens, "chores")),
        wakeup_digest_count=_env_int(
            env, "MINNI_CHORES_WAKEUP_DIGEST_COUNT",
            _opt_int(chores_raw, "wakeup_digest_count",
                     ChoresConfig.wakeup_digest_count, "chores")),
    )
    retrieval = RetrievalConfig(
        per_signal_depth=_env_int(
            env, "MINNI_RETRIEVAL_PER_SIGNAL_DEPTH",
            _opt_int(retrieval_raw, "per_signal_depth",
                     RetrievalConfig.per_signal_depth, "retrieval")),
        rrf_k=_env_int(
            env, "MINNI_RETRIEVAL_RRF_K",
            _opt_int(retrieval_raw, "rrf_k",
                     RetrievalConfig.rrf_k, "retrieval")),
        fused_chunks=_env_int(
            env, "MINNI_RETRIEVAL_FUSED_CHUNKS",
            _opt_int(retrieval_raw, "fused_chunks",
                     RetrievalConfig.fused_chunks, "retrieval")),
        fused_summaries=_env_int(
            env, "MINNI_RETRIEVAL_FUSED_SUMMARIES",
            _opt_int(retrieval_raw, "fused_summaries",
                     RetrievalConfig.fused_summaries, "retrieval")),
    )
    grey_default = _env_str(
        env, "MINNI_ROUTER_GREY_ZONE_DEFAULT",
        str(router_raw.get("grey_zone_default",
                           RouterConfig.grey_zone_default)))
    if grey_default not in ("light", "heavy"):
        raise ConfigError(
            "config: 'router.grey_zone_default' must be 'light' or "
            f"'heavy', got {grey_default!r}"
        )
    classifier = router_raw.get("classifier_enabled",
                                RouterConfig.classifier_enabled)
    if not isinstance(classifier, bool):
        raise ConfigError(
            "config: 'router.classifier_enabled' must be a boolean, "
            f"got {classifier!r}"
        )
    router = RouterConfig(
        light_context_budget_tokens=_env_int(
            env, "MINNI_ROUTER_LIGHT_CONTEXT_BUDGET_TOKENS",
            _opt_int(router_raw, "light_context_budget_tokens",
                     RouterConfig.light_context_budget_tokens, "router")),
        grey_zone_low=_env_float(
            env, "MINNI_ROUTER_GREY_ZONE_LOW",
            _opt_float(router_raw, "grey_zone_low",
                       RouterConfig.grey_zone_low, "router")),
        grey_zone_high=_env_float(
            env, "MINNI_ROUTER_GREY_ZONE_HIGH",
            _opt_float(router_raw, "grey_zone_high",
                       RouterConfig.grey_zone_high, "router")),
        classifier_enabled=_env_bool(
            env, "MINNI_ROUTER_CLASSIFIER_ENABLED", classifier),
        grey_zone_default=grey_default,
    )
    if not (0.0 <= router.grey_zone_low < router.grey_zone_high <= 1.0):
        raise ConfigError(
            "config: router grey zone must satisfy "
            "0 <= grey_zone_low < grey_zone_high <= 1, got "
            f"{router.grey_zone_low}..{router.grey_zone_high}"
        )

    tierb_enabled_raw = tierb_raw.get("enabled", TierBConfig.enabled)
    if not isinstance(tierb_enabled_raw, bool):
        raise ConfigError(
            "config: 'tierb.enabled' must be a boolean, "
            f"got {tierb_enabled_raw!r}")
    tierb_env_file = _env_str(
        env, "MINNI_TIERB_ENV_FILE",
        str(tierb_raw.get("env_file", TierBConfig.env_file)))
    tierb = TierBConfig(
        enabled=_env_bool(env, "MINNI_TIERB_ENABLED", tierb_enabled_raw),
        env_file=tierb_env_file,
        result_depth=_env_int(
            env, "MINNI_TIERB_RESULT_DEPTH",
            _opt_int(tierb_raw, "result_depth",
                     TierBConfig.result_depth, "tierb")),
    )
    if tierb.enabled and not tierb.env_file.strip():
        raise ConfigError(
            "config: 'tierb.env_file' is required when tierb.enabled "
            "is true — it names the machine-local env file holding "
            "SECOND_BRAIN_URL and the scoped read-only "
            "SECOND_BRAIN_READ_TOKEN; the token never lives in "
            "Minni config itself")
    config = Config(light=light, heavy=heavy, embeddings=embeddings,
                    store=store, chores=chores, retrieval=retrieval,
                    router=router, tierb=tierb,
                    source_path=str(cfg_path))
    logger.debug("loaded config from %s: %s", cfg_path,
                 config.tier_table())
    return config
