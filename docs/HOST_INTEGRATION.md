# Minni — Host Integration Guide

Minni is a library plus an optional proxy. A **host** is any
conversational program that adopts it: the host keeps its own
identity, its own model-calling code, and its own user interface;
Minni supplies the memory (one store, four tiers) and the per-turn
routing decision. This document is the integration contract.

Companion documents: `docs/CONFIGURATION.md` (every config key —
read it first; a host adopts a *configured instance*),
`docs/DESIGN_NOTES.md` (the design record), and
`integrations/hermes/INSTALL.md` (the worked example: Védís's
Hermes instance, Minni's first consumer).

Two roads exist, and a host picks by what it can do:

1. **The host API** (`minni/host.py`) — for a host that can call a
   Python library inside its own turn loop. The host assembles
   nothing itself; it asks Minni for each turn's view and routing
   decision, calls the chosen model itself, and writes the
   exchange back.
2. **The proxy** (`minni/proxy.py`) — for a host that speaks to an
   OpenAI-compatible provider endpoint and cannot (or should not)
   be modified per turn. The host points at the proxy as its
   single provider; the proxy runs the whole host-API flow on the
   host's behalf. Section 4.

---

## 1. The host API contract (`minni/host.py`)

One `Host` object wraps one configured instance:

```python
from minni.host import Host

host = Host.from_config_file("minni.toml")   # or Host(config)
```

`from_config_file` propagates configuration errors honestly: a
missing or malformed config raises `minni.config.ConfigError`
naming the exact key (see `docs/CONFIGURATION.md` §5). `Host` is a
context manager; `host.close()` closes the store.

### Conversation lifecycle

| Call | Arguments | Returns | Notes |
|---|---|---|---|
| `open_conversation(host, instance, title=None)` | `host`: the host program's name (e.g. `"hermes"`); `instance`: the instance's name within that host; `title`: optional | `Conversation` (store dataclass: `id`, `host`, `instance`, `title`, `started_at`, `ended_at`, `status`) | Creates the conversation row; the log starts empty. |
| `close_conversation(conversation_id)` | the id from `open_conversation` | `Summary` — the final (Tier M) summary | Writes the final summary over the whole log via the chores engine, then seals the log: appends to a closed conversation raise `StoreError`. Closing an already-closed conversation returns the existing final summary (idempotent, never duplicated). If the light endpoint cannot produce the summary, the error is raised honestly and the conversation stays open — it is never sealed without its summary. |
| `wakeup_digest(count=None)` | optional count; default is `chores.wakeup_digest_count` from config (house default 5) | `list[DigestEntry]`, newest first; each entry: `conversation_id`, `summary_id`, `title`, `text`, `created_at` | What a new conversation wakes up knowing: the most recent final summaries of past conversations. A host typically fetches this at conversation start and puts it where its model will read it. |

### The turn flow

| Call | Arguments | Returns |
|---|---|---|
| `take_turn(conversation_id, message, *, identity=None, pinned_tier=None, tool_turn=False, budget_tokens=None)` | `message`: the user's new message. `identity`: the host's identity text (e.g. its SOUL) for this turn — Minni passes it through verbatim and never owns, stores as its own, or edits it; a `Host` built with a default `identity` uses that when the argument is omitted. `pinned_tier`: `"light"` or `"heavy"` when the user has pinned a tier. `tool_turn`: true when the host declares this turn tool-bearing. `budget_tokens`: optional per-turn view budget, tighter than the router's history-guard threshold (the two numbers are distinct: the guard asks whether the light model could hold the whole history; the view budget asks how much of it this turn's view carries). | `TurnContext`: `conversation_id`, `view` (`AssembledView`), `decision` (`RoutingDecision`). |
| `record_turn(conversation_id, user_message, assistant_message, *, tier_served=None, working_updates=None)` | The exchange that actually happened. `tier_served`: the tier that served it, stamped on both log rows. `working_updates`: optional dict of Tier S blackboard writes for this conversation. | `(user_message_row, assistant_message_row)` — the two `Message` rows as written, with their gapless per-conversation `seq` values. |

The `AssembledView` carries the rendered `text` of the view, its
token `estimate`, the `untrimmed_tokens` estimate of the full
history, and an `over_budget` flag. The view is assembled in a
fixed order, each block labelled with its tier of origin so the
serving model can weigh it:

1. identity (host passthrough),
2. Tier S working state (the blackboard),
3. the living summary,
4. the recent log tail,
5. the fused retrieval block (local tiers, plus Tier B hits
   labelled with their source when the door is open).

Under a budget, only the log tail is trimmed — from the *view*,
never from the store. Summary, working state, identity, and
retrieval are never trimmed; if those blocks alone exceed the
budget, the view reports `over_budget` honestly instead of
silently dropping protected blocks. A light decision serves the
trimmed view; a heavy decision serves the untrimmed view (the
heavy tier's context is the host's configuration concern; Minni
reports the token count either way).

The `RoutingDecision` carries `tier` (`"light"` / `"heavy"`),
`rule_fired`, a human-readable `reason` (which ends with the
conversation's open-task state), `assembled_tokens`, `task_id`
when a task decided the turn, the cognitive-load `score`, and
`classifier_latency_ms` when the grey-zone classifier ran.

**The host calls the serving model itself.** `take_turn` never
calls a model; it assembles and decides. The host sends
`view.text` to the backend named by its config for
`decision.tier`, collects the reply, and calls `record_turn`.
This is deliberate: the host keeps its own streaming, tool-loop,
and UI behaviour; Minni decides *which mind speaks* and remembers
*what was said*, and does neither of the host's jobs.

### Blackboard passthrough

The serving model reads and writes Tier S through the host, so
working state survives across turns and tiers:

| Call | Arguments | Returns |
|---|---|---|
| `set_working(scope, scope_id, key, value)` | `scope`: `"conversation"` or `"instance"`; `scope_id`: the conversation id as a string, or the instance name; `value`: any JSON-serialisable value | `WorkingItem` |
| `get_working(scope, scope_id, key)` | as above | `WorkingItem` or `None` |
| `list_working(scope, scope_id)` | as above | `list[WorkingItem]` |

Scope law: reads match exactly one (scope, scope_id) — a
conversation's entries never leak into instance reads. The single
bridge is an explicit promotion in the store API; nothing promotes
silently.

### Failure semantics (what a host can rely on when things break)

- **Honest errors.** A down heavy endpoint surfaces as an error
  from the host's own model call; Minni never reroutes the turn
  to light behind the host's back (see the guarantees in §2). A
  failed `close_conversation` raises and leaves the conversation
  open. Configuration problems raise `ConfigError` at load time,
  not mid-conversation.
- **Queued chores.** `record_turn` never fails because a chore
  failed. If the light endpoint is down when the summary cadence
  fires, the refresh is queued as a pending chore, nothing partial
  is written, turns proceed, and the queue drains when the
  endpoint returns (the chores engine's `retry_pending`). The
  retrieval-indexing chore behaves the same way: its errors are
  logged and reported in its report, never raised into the turn.
- **Degraded retrieval labels.** If the embedding endpoint is
  down (or no vectors are stored), retrieval answers FTS-only and
  says so: the result metadata carries `degraded: True` and the
  reason. If Tier B is enabled but unavailable (env file missing,
  service stopped, bad answer), retrieval reports the adapter's
  status verbatim in its metadata and answers from the local
  tiers alone. A degraded answer is always labelled; a host may
  surface the label or log it, but it is never hidden from it.

---

## 2. Routing guarantees

A host integrating Minni can rely on these, because they are the
router's code order and the store's structure, not conventions:

- **No tools on light.** A turn the host declares tool-bearing
  (`tool_turn=True`) routes heavy, without exception — and in the
  proxy road, tool definitions are physically forwarded only on
  heavy turns. The light tier never sees a tool.
- **Sticky tasks.** While a heavy task is open in a conversation,
  its turns stay heavy until the task closes — a two-word
  follow-up to a build task is served by the mind that holds the
  task. Tasks are store records (`open`/`closed`, tier-stamped);
  the host opens and closes them through the store API the `Host`
  wraps.
- **User pin wins.** A host-supplied pin (or a recognised pin
  phrase in the message — "use the heavy model", "think hard",
  "keep it light", and kin) beats every other rule, including
  tools.
- **History guard.** If the assembled view exceeds
  `router.light_context_budget_tokens`, the turn goes heavy —
  the light model is never handed a view it cannot hold.
- **Every decision is logged.** Each routed turn writes exactly
  one `routing_log` row: tier, rule fired, reason, assembled-token
  estimate, and the open-task state. "Why did that turn go heavy?"
  is always answerable from the store.
- **No silent fallback.** If the configured light model is
  replaced by a fallback, that is a config change, visible in the
  tier table and the log — Minni never substitutes a model on its
  own. If the grey-zone classifier fails, the turn resolves to
  `router.grey_zone_default` and the log's reason says the
  classifier failed; it never silently pretends a verdict existed.
- **No compaction, ever.** The store has no window and no
  truncation path; views are trimmed, the record is not. The full
  log is the truth, summaries are navigation that points back to
  log spans.

The full precedence chain, in order: user pin → tools → sticky
task → history guard → cognitive load → grey-zone classifier
(light model, strict one-word verdict; the heavy model is never
spent deciding) → default light.

---

## 3. What a second host needs (the general shape)

Any host that can do one of the following can adopt Minni:

- call a Python API inside its turn loop (road 1), or
- point its model provider at an OpenAI-compatible endpoint
  (road 2, §4).

It needs its own instance config (`docs/CONFIGURATION.md`), its
own store file, and — for road 1 — the discipline to call
`record_turn` for every exchange, including ones it serves while
Minni's chores are degraded. Identity stays the host's: Minni
receives it per turn (or per `Host`) and passes it through.

---

## 4. The proxy road (`minni/proxy.py`)

For a host that speaks to an OpenAI-compatible provider, the
proxy is the whole integration: the host configures one
"custom" provider whose base URL is the proxy, and changes
nothing else.

### Why the proxy, not a plugin (the Hermes ladder)

M-08 studied the extension surfaces of the first consumer's host
(Hermes) before choosing a road, and the ladder is recorded here
because other hosts will meet the same shape:

1. **A memory plugin cannot route.** Hermes's MemoryProvider ABC
   covers recall and write-back only (`prefetch`,
   `queue_prefetch`, `sync_turn`, `on_session_end`). A
   model-provider plugin registers an endpoint; a context engine
   shapes context. **No plugin surface selects which
   provider/model serves an individual turn** — and per-turn
   selection is Minni's heart.
2. **The proxy can.** The host already knows how to talk to one
   OpenAI-compatible provider; the proxy *is* that provider, and
   behind it the full host-API flow runs per turn. This road is
   entirely Minni's own code and is available for any
   OpenAI-provider host.
3. **Patching the host** is the last resort, needed only if both
   roads above fail. For Hermes it was not needed; the host's
   tree is unmodified.

`integrations/hermes/INSTALL.md` is the worked example: her
config, the proxy runner, the flip script, and the serving-window
procedure, step by step.

### What the proxy does per turn

- **Main-turn detection.** A request whose system prompt matches
  the host's main identity fingerprint (first seen at ≥ 1000
  chars) is a conversational turn. Anything else is an
  **auxiliary call** and passes through untouched to the heavy
  backend — never recorded, never routed, never summarised.
- **Assembly + routing.** Main turns go through `Host.take_turn`:
  the request's own system prompt becomes the identity block
  (passthrough), and on a conversation's first turn the wake-up
  digest is appended to the assembled view. The router's decision
  is written to the routing log, as with any host.
- **Serving.** The proxy forwards the assembled view to the
  chosen tier's backend with that tier's configured model name.
  Tool definitions are forwarded **only on heavy turns**.
  Agent-loop continuations (requests carrying tool results) stay
  on the tier that opened the turn.
- **Streaming.** Streaming responses are relayed chunk-by-chunk;
  the model name in each chunk is rewritten to the model name the
  host configured, so the host sees its own provider answering.
  During backend silence an SSE comment heartbeat is emitted
  every 20 seconds — SSE comments are ignored by OpenAI clients,
  and the heartbeat keeps a host's stale-stream watch from
  killing a living turn while a slow tier evaluates a long
  prompt.
- **Write-back.** A completed exchange is recorded with
  `Host.record_turn` (chores and indexing fire there, as with any
  host). Non-streaming and streaming turns are both recorded.
- **Conversation boundaries.** When a fresh session's first user
  message arrives after turns were recorded, the proxy closes the
  previous conversation (its final Tier M summary is written) and
  opens a new one. `POST /minni/close` closes the open
  conversation explicitly and returns its final summary. The
  proxy holds no state of its own beyond the open conversation's
  id — the store is the truth.
- **Failure shape.** A backend failure surfaces to the host as an
  honest `502` naming the tier and the backend call that failed.
  The proxy never answers from the other tier instead.

The proxy is a plain process, run only while a host is being
served. Its listen address and port come from `--host`/`--port`
or the `MINNI_PROXY_HOST` / `MINNI_PROXY_PORT` environment —
loopback by default.

### Enable/disable discipline

- **A host must never be left pointing at a proxy that is not
  running.** A provider base URL aimed at a stopped proxy makes
  every turn fail; that is the one integration state that must
  never persist.
- **At rest, the flip is OFF.** The proven pattern (Hermes,
  `integrations/hermes/minni-flip.sh`) is a one-line config flip
  of the host's `base_url` between the proxy and the host's
  direct backend. `off` restores the exact pre-Minni value, so
  with Minni disabled the host's behaviour is byte-identical to
  before the integration, and its startability never depends on
  Minni.
- **Enabling is an ordered window:** start the light-tier serve
  (if it is a working-window process), start the proxy, flip on,
  serve the host. Closing runs in reverse: host stops, flip off,
  proxy stopped, light serve stopped. Before the first flip, back
  up the host's config (the Hermes road keeps
  `config.yaml.pre-minni.bak` beside the original).
- The host's identity files are never touched by either road:
  Minni changes which mind speaks, never who is speaking.
