# Minni — Configuration Reference

Every endpoint, model name, and threshold in Minni comes from one
per-instance TOML data file (plus optional environment overrides).
Nothing is hardcoded in code. This document is the complete
reference: a reader who has never seen the code can configure a new
instance from this document alone.

Companion documents: `docs/DESIGN_NOTES.md` (why the system is
shaped this way), `docs/HOST_INTEGRATION.md` (how a host program
adopts a configured instance).

---

## 1. File layout for an instance

An instance is just two files, placed wherever the operator wants
them:

| File | What it is |
|---|---|
| `minni.toml` | The instance's configuration (this document describes every key). Any filename works; `minni.toml` is the convention. |
| the store file | One SQLite database (WAL mode) holding the full conversation log, summaries, Tier S blackboard, tasks, routing log, and retrieval index. Its path is the `store.path` key. While the store is open, SQLite keeps `-wal` and `-shm` sidecar files beside it; they are part of the store, not separate data. |

There is no other instance state. Minni is never a permanent
service: the config and store persist as data, and processes start
and stop as wanted.

### Where the config file is found

`minni.config.load_config` (and everything built on it, such as
`Host.from_config_file`) resolves the config path in this order:

1. an explicit path argument passed by the host program,
2. the `MINNI_CONFIG` environment variable,
3. `./minni.toml` in the process's current working directory.

There is no home-directory search and no other magic: an instance's
config is found exactly where its operator put it. A relative
`store.path` resolves from the process's working directory, so an
absolute store path is the safer choice for an installed instance.

### Starting from the example

The repo ships `minni.toml.example` at its root, documenting every
key with the house defaults of section 3 below. Copy it to
`minni.toml` and edit. Python ≥ 3.11 is the only runtime
requirement; the core package uses the standard library only.

Verify a written config before first use — this loads the file,
applies any environment overrides, validates every key, and prints
the resolved tier table:

```bash
python -c "from minni.config import load_config; \
import json; print(json.dumps(load_config('minni.toml').tier_table(), indent=2))"
```

A bad config fails here with a `ConfigError` naming the exact key
(see section 5), never later with a mysterious connection error to
an invented endpoint.

---

## 2. The sections and keys

Types are TOML types. **Required** keys have no default anywhere:
if one is missing, loading fails (section 5). **Optional** keys
fall back to the default shown, which is the ROADMAP §2 default;
an instance overrides any of them in its own file.

### [tiers.light] — the light serving tier (required table)

Conversation and the memory chores run here. The light tier never
sees tools (see `docs/HOST_INTEGRATION.md`).

| Key | Type | Required | Meaning |
|---|---|---|---|
| `endpoint` | string (http/https URL) | yes | OpenAI-compatible base URL of the light backend, including its API prefix (Ollama's OpenAI-compatible API lives under `/v1`). |
| `model` | string | yes | The model name exactly as the backend knows it. |

### [tiers.heavy] — the heavy serving tier (required table)

Thinking, building, debugging, and all tool-bearing turns run
here. Same two keys as the light tier, both required:

| Key | Type | Required | Meaning |
|---|---|---|---|
| `endpoint` | string (http/https URL) | yes | OpenAI-compatible base URL of the heavy backend, including its API prefix. |
| `model` | string | yes | The model name exactly as the backend knows it. |

### [embeddings] — the embedding backend (required table)

Used by retrieval to embed chunks (as a between-turns chore) and
each query. Same shape, both keys required:

| Key | Type | Required | Meaning |
|---|---|---|---|
| `endpoint` | string (http/https URL) | yes | OpenAI-compatible base URL of the embeddings backend. |
| `model` | string | yes | The embedding model name. |

### [store] (required table)

| Key | Type | Required | Meaning |
|---|---|---|---|
| `path` | string | yes | Path of the instance's SQLite store file. Created on first open, with the schema migrated to the current version. One store file per instance; two hosts may share one file (WAL + busy-timeout behaviour is proven), but one file per instance is the normal shape. |

### [chores] — memory-chore cadence (optional table)

The chores (living-summary refresh, final summaries, indexing) run
on the light tier, between turns.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `refresh_every_messages` | integer > 0 | 12 | Refresh the living summary after this many new messages since the last refresh. |
| `refresh_tail_tokens` | integer > 0 | 6000 | Refresh the living summary when the unsummarised tail is estimated over this many tokens. Whichever of the two triggers fires first wins. |
| `wakeup_digest_count` | integer > 0 | 5 | How many of the most recent final (Tier M) summaries, newest first, a new conversation's wake-up digest carries. |

### [retrieval] — fused retrieval depth (optional table)

Retrieval fuses three signals — FTS5 keyword search, embedding
cosine, and Tier B when its door is open — by reciprocal-rank
fusion (RRF).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `per_signal_depth` | integer > 0 | 50 | Candidates each signal contributes before fusion. |
| `rrf_k` | integer > 0 | 60 | The RRF constant `k` in `1 / (k + rank)`. |
| `fused_chunks` | integer > 0 | 8 | Fused chunks placed in a turn's assembled view. |
| `fused_summaries` | integer > 0 | 3 | Tier M (final) summaries additionally placed in the assembled view. |

### [router] — routing thresholds (optional table)

The router's rule chain itself is fixed (charter order: user pin,
tools, sticky task, history guard, cognitive load, grey-zone
classifier, default light); these keys tune its thresholds.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `light_context_budget_tokens` | integer > 0 | 24000 | The history-length guard: if a turn's assembled view is estimated over this many tokens, the turn goes heavy. Size it to the light model's real serving context — see section 6. |
| `grey_zone_low` | float | 0.35 | Cognitive-load scores below this resolve light without further checks. Must satisfy `0 ≤ grey_zone_low < grey_zone_high ≤ 1`. |
| `grey_zone_high` | float | 0.65 | Cognitive-load scores above this resolve heavy. |
| `classifier_enabled` | boolean | true | Inside the grey zone, let the light model classify the turn with a strict one-word verdict prompt. The heavy model is never spent deciding. |
| `grey_zone_default` | string, `"light"` or `"heavy"` | `"light"` | Where a grey-zone turn lands when the classifier is disabled, or its verdict fails or cannot be parsed. The routing log says which happened. |

### [tierb] — Tier B, the Bifröst door (optional table, READ-ONLY)

Tier B is the house's second brain (Bifröst), consulted read-only
as a third retrieval signal. The door is **closed by default**.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | boolean | false | Open the door for this instance. |
| `env_file` | string (a PATH) | `""` | Required when `enabled` is true. The path of a machine-local env file the adapter sources in-process at runtime for `SECOND_BRAIN_URL` and `SECOND_BRAIN_READ_TOKEN` (a scoped read-only token). See section 7 — the secret itself never appears in Minni config. |
| `result_depth` | integer > 0 | 50 | Tier B candidates contributed pre-fusion. |

State of the wiring: a genuine read-only query path into the live
Bifröst service exists and is wired behind this config (the
adapter issues GET requests only, with the read-only credential;
writes are refused upstream). If the env file is missing or
unreadable, the service is stopped, or it answers badly, the
adapter reports itself unavailable with the reason, retrieval
answers from the local tiers alone, and no turn ever fails because
Tier B is absent.

---

## 3. The house defaults (ROADMAP §2, as amended)

These are the values in `minni.toml.example`, inventoried live on
the house's first machine (purplelongship) on 2026-11-29. They are
one house's inventory, not Minni constants — another machine fills
in its own endpoints the same way.

| Slot | Default |
|---|---|
| Light tier | `gemma4-e4b-heretic` (the gemma-4-E4B-it ultra-uncensored-heretic GGUF at Q4_K_M), served by a **user-level** Ollama on port 11435: `endpoint = "http://127.0.0.1:11435/v1"` |
| Light fallback | `gemma4viking4b` on the same serve. A fallback is a config edit of `tiers.light.model`, and its use must be visible in the routing log — never silent. (The system Ollama's `phi3:mini` was retired as a fallback: it conflated facts in the chore bake-off, and a fallback that conflates facts is no fallback for the chore tier.) |
| Heavy tier | `gemma-4-26B-A4B-it-heretic.Q8_0` (the Gufo 26B heretic) via Gufo: the example file's endpoint is that machine's Gufo address on port 11445, path `/v1`. |
| Embeddings | `nomic-embed-text` via the system Ollama: the example file's endpoint is that machine's system-Ollama address on port 11434, path `/v1`. |
| Chores | 12 messages / ~6000 tail tokens / digest of 5. |
| Retrieval | per-signal 50 / RRF k = 60 / fused 8 chunks + 3 summaries. |
| Router | budget 24000 / grey zone 0.35–0.65 / classifier on / grey-zone default light — unless section 6 applies. |

The user-level Ollama serve is a plain process, started for a
working window and stopped after it — never a service:

```bash
OLLAMA_MODELS=/home/volmarr/.ollama/models \
OLLAMA_HOST=127.0.0.1:11435 \
OLLAMA_CONTEXT_LENGTH=65536 \
ollama serve
```

Stop it with the bracket pattern (so the kill never matches its
own command line), then verify the window is closed and the system
serve is untouched:

```bash
pkill -f 'ollama serv[e]'
curl http://127.0.0.1:11435/v1/models   # must now fail: window closed
curl http://127.0.0.1:11434/v1/models   # system serve still answers, if it binds loopback
```

(Substitute the system serve's configured address where it does
not bind loopback — on the house's first machine it is reached at
the address in the example file.)

---

## 4. Environment overrides: `MINNI_*`

Every key can be overridden by an environment variable. Overrides
are applied after the file is read and **always win**. They exist
for wrappers, tests, and one-off runs; the file remains the
instance's durable record.

| Variable | Overrides |
|---|---|
| `MINNI_CONFIG` | Which config file to load (a path, not a key). |
| `MINNI_LIGHT_ENDPOINT` | `tiers.light.endpoint` |
| `MINNI_LIGHT_MODEL` | `tiers.light.model` |
| `MINNI_HEAVY_ENDPOINT` | `tiers.heavy.endpoint` |
| `MINNI_HEAVY_MODEL` | `tiers.heavy.model` |
| `MINNI_EMBEDDINGS_ENDPOINT` | `embeddings.endpoint` |
| `MINNI_EMBEDDINGS_MODEL` | `embeddings.model` |
| `MINNI_STORE_PATH` | `store.path` |
| `MINNI_CHORES_REFRESH_EVERY_MESSAGES` | `chores.refresh_every_messages` |
| `MINNI_CHORES_REFRESH_TAIL_TOKENS` | `chores.refresh_tail_tokens` |
| `MINNI_CHORES_WAKEUP_DIGEST_COUNT` | `chores.wakeup_digest_count` |
| `MINNI_RETRIEVAL_PER_SIGNAL_DEPTH` | `retrieval.per_signal_depth` |
| `MINNI_RETRIEVAL_RRF_K` | `retrieval.rrf_k` |
| `MINNI_RETRIEVAL_FUSED_CHUNKS` | `retrieval.fused_chunks` |
| `MINNI_RETRIEVAL_FUSED_SUMMARIES` | `retrieval.fused_summaries` |
| `MINNI_ROUTER_LIGHT_CONTEXT_BUDGET_TOKENS` | `router.light_context_budget_tokens` |
| `MINNI_ROUTER_GREY_ZONE_LOW` | `router.grey_zone_low` |
| `MINNI_ROUTER_GREY_ZONE_HIGH` | `router.grey_zone_high` |
| `MINNI_ROUTER_CLASSIFIER_ENABLED` | `router.classifier_enabled` (accepts `1/true/yes/on`, `0/false/no/off`) |
| `MINNI_ROUTER_GREY_ZONE_DEFAULT` | `router.grey_zone_default` |
| `MINNI_TIERB_ENABLED` | `tierb.enabled` (boolean spellings as above) |
| `MINNI_TIERB_ENV_FILE` | `tierb.env_file` |
| `MINNI_TIERB_RESULT_DEPTH` | `tierb.result_depth` |

A malformed override (a non-integer where an integer belongs, an
unknown boolean spelling) is a `ConfigError` naming the variable,
exactly like a malformed file value.

---

## 5. The config law

- **No code defaults for endpoints.** The required keys —
  `tiers.light.endpoint`, `tiers.light.model`,
  `tiers.heavy.endpoint`, `tiers.heavy.model`,
  `embeddings.endpoint`, `embeddings.model`, `store.path` — have
  no default in code, by design. Minni never silently invents an
  endpoint, a model, or a store location.
- **A missing key is a named error.** A missing file, malformed
  TOML, a missing or empty required key, a non-URL endpoint, a
  non-positive integer, or an out-of-order grey zone each raise
  `ConfigError` whose message names the exact key (for example
  `config: 'tiers.light.model' is required ...`) and says how to
  fix it.
- **Optional tuning keys are different, deliberately.** The §2
  numbers (cadence, retrieval depth, router thresholds) were
  settled by the roadmap as configuration defaults, so they carry
  the defaults shown in section 2 — in the dataclass defaults and
  in the example file — and any instance may override them.
- **Changing a default is a config edit, never a code change.**
  A different light model, a wider history guard, a deeper
  retrieval: all are one-line edits to the instance's own file.

---

## 6. Serving the light model: the context-width note

The base `gemma4-e4b-heretic` registration in Ollama bakes
`num_ctx 16384`. Model parameters override the serve's context
setting, and Ollama's `/v1` endpoint ignores per-request options —
so a host whose assembled view runs larger than 16k tokens cannot
be served by the base registration, however the serve is started.
(Védís's Hermes instance is the proven case: her identity prompt
alone is ~25k tokens.)

The fix keeps the **same weights**: register a variant of the base
model whose only difference is a wider `num_ctx`, and point the
instance's `tiers.light.model` at the variant.

```bash
printf 'FROM gemma4-e4b-heretic\nPARAMETER num_ctx 65536\n' > Modelfile.64k
OLLAMA_HOST=127.0.0.1:11435 ollama create gemma4-e4b-heretic-64k -f Modelfile.64k
```

```toml
[tiers.light]
endpoint = "http://127.0.0.1:11435/v1"
model = "gemma4-e4b-heretic-64k"   # same weights blob, num_ctx 65536
```

Two companion settings make the wider context real:

- Start the serve with the matching context length:
  `OLLAMA_CONTEXT_LENGTH=65536` (see the serve command in
  section 3).
- Size the router's history guard to the deployment: below the
  serving context, above the host's fixed overhead. Védís's
  instance uses `light_context_budget_tokens = 49152` — above her
  ~25k-token identity view, so identity size alone never pins her
  turns heavy, and below the 65536 serving context, so the guard
  still fires on genuinely long histories. A host with a small
  identity keeps the 24000 default.

---

## 7. Tier B's env-file pattern (secrets)

Tier B's credential never lives in Minni. The pattern, exactly:

1. The machine keeps a local env file (outside the repo, in the
   operator's own config territory) holding two lines:

   ```
   SECOND_BRAIN_URL=<the Bifröst service base URL>
   SECOND_BRAIN_READ_TOKEN=<the scoped read-only token>
   ```

2. Minni config names **only the path**: `tierb.env_file`.
3. At runtime the adapter sources that file **in-process**, on
   that machine only, and uses the values to issue its GET
   requests. The token is never copied into the Minni config, the
   store, code, logs, or any report; config reprs and this
   document carry the path, never the value.
4. `enabled = true` without an `env_file` is a `ConfigError` at
   load time — the door cannot be opened halfway.

The credential itself is read-only upstream, the adapter's surface
exposes no write method, and its transport issues GET only:
read-only is enforced at three independent levels.
