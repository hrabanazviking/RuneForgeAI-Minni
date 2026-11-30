# Minni — Design Notes

Architecture decisions taken while scaffolding (M-00). The charter
(`HERMES_ROUTER_AND_TIERED_MEMORY_DESIGN.md`) governs; the roadmap
(`ROADMAP.md`) sequences the build. These notes record only what the
slices themselves decided.

## M-00 — Scaffold and configuration law

- **Package shape.** A single Python package `minni/` with the
  roadmap's module map: `config`, `store`, `chores`, `retrieval`,
  `router`, `assembly`, `tierb`, `host`, `client`. Modules talk
  through internal APIs only; no module reaches into another's
  tables.
- **Standard library only for the core.** `pyproject.toml` declares
  no runtime dependencies: TOML via `tomllib`, HTTP via `urllib`,
  storage via `sqlite3`. Fewer moving parts, nothing to install on
  a new host. `pytest` is the only test dependency.
- **Configuration law.** Endpoints, model names, and thresholds
  enter only through a TOML data file plus `MINNI_*` environment
  overrides (env wins). The required keys — both tiers'
  endpoint+model, embeddings endpoint+model, and the store path —
  have **no defaults in code**: a missing or malformed config raises
  `ConfigError` naming the exact key. Minni never silently invents
  an endpoint. Optional numeric tuning keys carry the ROADMAP
  section 2 defaults (chore cadence 12 messages / ~6,000 tokens /
  digest of 5; retrieval depth 50, RRF k=60, fused 8 + 3), because
  the roadmap itself settled those numbers as configuration
  defaults; they live in the example file and the dataclass
  defaults, and any instance can override them in its own file.
- **Config search order.** Explicit path argument, then
  `MINNI_CONFIG`, then `./minni.toml`. No home-directory magic: an
  instance's config is found where its operator put it.
- **Logging.** The package logger `minni` with per-module children;
  library code never prints.
- **Trivial paths are real.** Every skeleton module ships working
  code, not pseudocode: the cadence predicate (`chores`), RRF fusion
  (`retrieval`), the chars/4 token heuristic (`assembly`), the Tier B
  adapter protocol (`tierb`), and a complete stdlib OpenAI-compatible
  client (`client`) that later slices and proofs call for real.
- **The store at M-00** opens SQLite in WAL mode and records a
  schema version; the full versioned schema lands in M-01.
