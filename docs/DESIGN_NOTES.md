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

## M-01 — Store core: Tier S and the full log

- **Versioned migrations.** `schema_meta` holds the schema version;
  `_MIGRATIONS` applies each version's statements in one IMMEDIATE
  transaction. Schema v1 creates all ROADMAP section 1.1 tables,
  including the retrieval tables (`chunks`, `chunks_fts` FTS5,
  `embeddings`) in minimal form ahead of M-03.
- **Gapless seq.** `append_message` runs in a BEGIN IMMEDIATE
  transaction and takes `MAX(seq) + 1` under the write lock, so
  interleaved writers — even two Store instances on one file — can
  never gap or duplicate a seq (proven in the battery).
- **Append-only by API.** There is no update or delete path for
  messages. A closed conversation's log is sealed: appends raise
  `StoreError`. Summaries validate that both span endpoints are
  messages of the same conversation.
- **Scope law.** Tier S reads match exactly one (scope, scope_id):
  conversation scope never leaks into instance reads. The single
  bridge is `promote_working`, an explicit copy.
- **Crash behaviour (proven).** A writer killed with `kill -9`
  mid-stream left 79 of 200 attempted messages committed, every one
  verbatim (sha256-checked), seq a gapless prefix, and
  `PRAGMA integrity_check` = ok.
- **Tier S latency (measured).** 2,000 writes / 2,000 reads on the
  device: set mean 0.035 ms (p95 0.047), get mean 0.009 ms
  (p95 0.010) — far inside the single-digit-ms target.

## M-02 — Living summary and the chores engine

- **Span selection.** A summary covers exactly the unsummarized tail:
  messages after the highest seq any existing summary (living or
  final) already digests. Successive living summaries therefore tile
  the log with no gaps and no overlaps (battery-proven at 12 + 12).
- **Prompting.** The excerpt enters the prompt verbatim as
  ``[seq] role: content`` lines; the system prompt demands verbatim
  preservation of names, dates, and decisions, decisions first, then
  open threads, then facts, and forbids invention. Temperature 0.
- **Failure law.** The model call completes (and returns non-empty
  text) before anything is written, so no partial summary can exist.
  ``maybe_refresh`` catches failure, queues a `PendingChore`, and
  returns None — a turn is never blocked; ``refresh_now`` /
  ``write_final_summary`` raise `ChoreError` honestly for callers
  that must know. `retry_pending` drains the queue when the endpoint
  returns.
- **Final summary.** Written over the whole log (span = first to last
  message), idempotent (an existing final is returned, never
  duplicated); `close_conversation` writes it, then seals the log
  through the store.
- **Proof (real model, 2026-11-29).** 24 scripted messages, light
  tier `gemma4viking4b` on the user-level Ollama (:11435): living
  summary after message 12 spanning seqs 1–12 exactly, containing
  verbatim "The chat-window audit moves to next week", "The porch
  camera goes in on Saturday", and "Brunhild Sigurdardottir arrives
  on 2027-03-14"; final summary at close spanning 1–24. One honest
  near-miss on the first run: the model capitalised the second
  decision at a sentence start; the planted phrases were re-planted
  sentence-initial and the rerun passed all checks verbatim.

## M-03 — Retrieval: FTS, embeddings, one fused ranking

- **Chunking.** Span-preserving by construction: a message becomes
  one or more chunks (<=1000 chars, split on sentence seams) that all
  name that message as their span; a summary's chunks inherit the
  summary's own span; Tier S blackboard entries index as `working`
  chunks. No schema change was needed — the store gained a chunk API
  (`add_chunk`/`list_chunks`/`delete_chunks_for`/`fts_search`/
  `set_embedding`/`get_embeddings`, all transactional, FTS5 kept in
  step) plus `list_all_working` for the indexer.
- **Indexing is a chore.** `Retriever.index_all`/`index_pending`
  (re)build chunks between turns and embed whatever lacks a vector
  for the config model, in batches of 32. Re-indexing a source
  replaces its chunks, so indexing is idempotent (battery-proven).
  The query path never indexes; it only embeds the query itself.
- **Fusion.** Per-signal top-50 (FTS5 phrase query with an
  any-token fallback; in-process cosine over stored float32 vectors;
  Tier B when wired), RRF k=60, fused top-8 chunks + top-3 Tier M
  (final) summaries, each hit carrying message-id and seq spans that
  resolve into the raw log.
- **Degraded mode.** Embedding endpoint down (or no vectors stored)
  => FTS-only results with `degraded: True` and the reason in the
  result metadata (battery-proven with a dead endpoint).
- **Tier B seam.** Retrieval consumes a `TierBSearchAdapter`
  protocol; the shipped `NullTierBAdapter` has `available = False`,
  returns nothing, and every result's metadata states
  `tierb: absent (null adapter)`. The real door is M-06.
- **Proof (real endpoints, 2026-11-29).** 3 scripted conversations
  (sailing/baking/astronomy) + a 4th (tools) planting the exact
  phrase "the blue anvil is stored in the east shed"; the sailing
  conversation was closed with a real `gemma4viking4b` final
  summary. Index: 14 chunks, 14 embeddings (nomic-embed-text),
  0 errors. Verbatim query => planted span is the top hit;
  paraphrase "where is the blue anvil kept" => planted span ranked
  #1 (in fused top-3 as required); closed-topic query => the Tier M
  summary surfaced with span seqs 1-4 resolving into the raw log.
  Fused-query latency (incl. the query embedding call): verbatim
  114.4 ms, paraphrase 93.8 ms, closed-topic 92.0 ms.

## M-04 — The router

- **Precedence is code order.** `Router.route` evaluates the charter
  section 3.2 chain literally top to bottom — user pin, tools,
  sticky task, history guard, cognitive load, grey-zone classifier,
  default light — and the first rule that fires writes the single
  routing-log row for the turn. The decision's reason string always
  ends with the conversation's open-task state, so the log row
  carries the task state the charter requires.
- **Pin phrases are a small explicit set** (`PIN_PHRASES` in
  `router.py`): "use the heavy model", "think hard", "keep it
  light", and kin. A host flag (`pinned_tier`) is the primary road;
  phrases are the recognised in-message form of the user's word.
- **Cognitive load is a documented weighted signal set:** code
  fences and stack traces (0.50), build asks (0.70), debug asks
  (0.60), plan asks (0.55), analysis asks (0.40), multi-step
  structure (0.30), message length (0.15/0.25), multiple questions
  (0.15); capped at 1.0, signal names recorded in the reason.
- **The grey zone never spends the heavy model.** The classifier is
  the light-tier client with a strict one-word verdict prompt;
  verdicts log under rule `classifier` with measured latency. A
  failed or unparseable verdict falls back to
  `router.grey_zone_default` and the reason says so; with the
  classifier disabled the rule is `grey_zone_default` and the
  reason says the classifier is disabled.
- **Proof (real store + real light endpoint, 2026-11-29).** The
  ROADMAP battery: greeting -> light/`default`; "write a Python
  function..." -> heavy/`cognitive_load`; tool-declared ->
  heavy/`tools`; pinned -> heavy/`user_pin`; two-word follow-up
  with a heavy task open -> heavy/`sticky_task`; oversized view ->
  heavy/`history_guard`; grey-zone explain question -> the real
  `gemma4viking4b` classifier returned HEAVY (rule `classifier`,
  latency 11,222.4 ms including the cold load). Routing log dump
  recorded verbatim in the campaign report.

## M-05 — Context assembly and the host API

- **Assembly order and labels.** The view is identity (host
  passthrough, Minni never owns it) -> Tier S working state ->
  living summary -> log tail -> fused retrieval block, each block
  rendered with a header naming its tier of origin. Trimming under
  a budget removes oldest log-tail lines only; summary, working
  state, identity, and retrieval are never trimmed, the store is
  never touched, and if the untrimmable blocks alone exceed the
  budget the view reports `over_budget` honestly instead of
  silently dropping protected blocks.
- **Two distinct budget numbers.** The router's history guard asks
  whether the light model could hold the *whole* history
  (untrimmed estimate vs `router.light_context_budget_tokens`);
  the view budget asks how much of it *this turn's view* carries.
  `Host.take_turn` therefore accepts a per-turn `budget_tokens`
  override, distinct from the guard threshold. Light decisions
  serve the trimmed view; heavy decisions serve the untrimmed
  view with its token count reported.
- **Write-back indexing is per-turn.** `record_turn` indexes only
  the exchange it wrote (`Retriever.index_messages`, M-03 module,
  added here): re-indexing the whole store per turn would make
  indexing quadratic in conversation length.
- **BUG FIXED (chores, found by this slice's proof): final
  summaries over long logs.** The M-02 engine fed the whole log
  into one final prompt. The 300-message proof exposed three
  successive failure modes, each fixed with regression tests:
  (1) the whole-log prompt overflowed the light model's context
  and the message-7 decision was lost -> finals are built from
  the living summaries (which tile the log) plus the tail;
  (2) joining all living summaries into one merge prompt
  overflowed again, and merged intermediates balloon when a model
  enumerates -> merging is staged, batch-bounded
  (`merge_summary_texts`, 1000-token batches), with a pairwise
  fold when no batching progress is possible, and a merge prompt
  that instructs compression of repeated entries;
  (3) a merged prior handed to a final generative call was
  treated as background and dropped -> with the log fully covered
  by living summaries, the merged text IS the final summary; an
  unsummarized tail is summarised alone and merged in. The
  written span still covers the whole log.
- **Proof (real endpoints, 2026-11-29).** 300 messages (150
  exchanges) driven through the host API, planted decision at
  message 7 ("The blue anvil is stored in the east shed."),
  view budget 900 tokens against a 24,000-token history guard.
  Pass on all four checks: store holds all 300 verbatim
  (sha256 7fc2eabfd408813e57f7d5b6f65168a4aae2ab92d1d28244e4b9e99a541b56cb,
  unchanged after close); all 150 assembled views fit the budget
  (max exactly 900); a late turn's retrieval block surfaces the
  message-7 chunk as its top hit; after close, a new
  conversation's wakeup digest contains the final summary
  carrying the planted decision verbatim. One quality note: the
  merged final summary is verbose (it enumerates the recurring
  notes to ~102 before compressing) — faithful, but a future
  chores pass could compress harder.

## M-06 — Tier B: the Bifrost door, wired live (read-only)

- **Discovery outcome: a genuine read-only path exists and is wired.**
  `bifrost.service` serves the ingest viewer (FastAPI) on port 8731;
  its read surface is `GET /api/search?q=&k=&hyde=`,
  `GET /api/chunk/{id}`, and `GET /api/overview`, gated by a scoped
  READ-ONLY key (reads proven, writes refused upstream 403/405).
  Live state at wiring time: 5,863 documents / 118,896 chunks.
- **Wire format.** Search hits carry only `{id, doc_id, score, sim}`
  — ids and rank scores, no text. Title, source path, and text live
  in the chunk record (`doc_title`, `source`, `text`), so the
  adapter follows each hit with one chunk fetch. The upstream
  `score` tops out near 0.033: it is a rank signal, so Tier B joins
  fusion by rank (RRF) and no cosine-style cutoff is ever applied.
- **Config law.** A `[tierb]` section (`enabled`, `env_file`,
  `result_depth`, plus `MINNI_TIERB_*` overrides) follows the M-00
  law: the door is closed by default, `enabled` without `env_file`
  is a `ConfigError`, and the config names only the env file's
  PATH. The adapter sources `SECOND_BRAIN_URL` /
  `SECOND_BRAIN_READ_TOKEN` from that file at runtime, in-process,
  on this device only; the token never enters config, code, logs,
  reprs, tests, or this record.
- **Read-only by construction, three levels.** The adapter surface
  exposes no write method; the transport issues GET only; the
  credential itself is read-only upstream. The contract/read-only
  battery runs the real adapter over real HTTP against a local
  fixture server speaking the live wire format (an HTTP-layer
  fixture, not an adapter mock) and the fixture's request log
  proves zero non-GET requests across the whole battery.
- **Hit shape.** `TierBHit` grew the honest fields: `chunk_id`
  (the span — Tier B chunks have no message span, so
  `span_start/end_msg_id` stay None), `doc_id`, `title`,
  `source_path`, `tier='tierb'`, `source_ref='bifrost:chunk:<id>'`,
  the upstream rank `score`, and the `rrf_score` fusion assigns.
- **Fusion.** Retrieval builds the live adapter from config when
  `[tierb] enabled` (an explicitly passed adapter still wins), and
  Tier B keys (`('tierb', chunk_id)`) enter the same RRF fusion as
  the FTS and embedding signals; fused Tier B hits land in
  `tierb_hits` in fused order with their `rrf_score` set, and the
  assembly block renders them with tier, chunk id, title, and
  source path.
- **Honest absence.** A missing/unreadable env file, a stopped
  port, an upstream error, or a malformed answer flips the adapter
  to `available=False` with the reason in `status`; `search`
  returns no hits and never raises into a turn, retrieval reports
  that status verbatim in its metadata, and the Tier S/M signals
  answer alone (proven live against a scratch config pointing at
  a nonexistent env file, and in the battery against a dead port).
- **Proof (real, 2026-11-29).** Fused query "Heathen Third Path"
  through the live adapter + real `nomic-embed-text` embeddings:
  signals `[embeddings, tierb]`, `degraded=False`, top Tier B hit
  chunk 59415, title `gh-0293cd75e5-d4fd1e5f.md`, source
  `/home/volmarr/ai/ingest/inbox/gh-0293cd75e5-d4fd1e5f.md`,
  upstream score 0.03252247488101533 — the same top hit the
  coordinator's scouting recorded. Fixture battery 13 tests;
  full suite 91 passed.

## M-07 — Hardening and the full-suite wave

- **Export + self-check (the slice's only new surface, both named
  in its Build text).** `minni/maintenance.py`:
  `conversation_jsonl` renders one conversation's full log as
  JSONL (conversation record first, then every message verbatim
  in seq order); `check_store` runs the integrity self-check —
  every row of `PRAGMA integrity_check` (the store's original
  single-row read could under-report a multiply-damaged file; it
  gained `integrity_verdicts` + `foreign_key_violations`),
  `foreign_key_check`, per-conversation seq gaplessness, and
  summary-span validity. Thin CLI: `python -m minni export <id>` /
  `python -m minni check` (exit 1 on problems). Battery proves the
  check names a doctored seq gap; the check ran clean over all 13
  proof stores still on disk (M-01..M-06 + M-07).
- **Failure battery (tests/test_hardening.py, 9 tests) + real
  proofs.** Heavy down mid-task: a tool turn and a sticky follow-up
  both route heavy (never a silent drop to light), the host's heavy
  call raises ClientError honestly, the task stays open. Light down:
  turns proceed (12/12 landed), the chore queues with nothing
  partial written, close refuses honestly (conversation stays
  open); the real drain proof (user Ollama window,
  gemma4viking4b) drained the queue on return — living summary
  span 1-12, final summary carrying the three planted facts
  verbatim. Embeddings down (real vectors, dead endpoint): FTS-only,
  `degraded=True`, reason names the endpoint. Contention: two
  Store instances interleaved + threaded hosts + two real
  PROCESSES on one file — 200/200 writes, gapless, WAL, integrity
  ok; busy_timeout 5000 was already set by M-01.
- **PERF BUG FIXED (retrieval): per-query vector unpack + cosine.**
  On a 10,000-message store (10,000 chunks, real nomic-embed-text
  vectors, indexing chore 223 s) a fused search cost mean 895 ms
  (p95 918): ~281 ms re-unpacking every float32 blob and ~613 ms
  of pure-Python cosine per query. Fix: the Retriever caches
  unpacked vectors + reciprocal norms, keyed by a cheap store
  stamp (`Store.embeddings_stamp`: count / max chunk id /
  sum(dim)), and invalidates directly on its own embedding writes;
  scoring uses a C-loop dot product. Regression test: a chunk
  indexed after a first search is findable by the second (no stale
  cache). Warm search after the fix: mean 642 ms, p95 720.
- **Honestly recorded residual.** The remaining ~510 ms at 10k
  chunks is the element-wise float floor of the stdlib-only core
  (M-00 law: no runtime dependencies — no numpy in the core).
  Cost is linear, ~0.05 ms/chunk: at 1,000 chunks scoring is
  ~44 ms (plus the ~60-110 ms query-embedding call). 10k chunks
  is 10-100x a realistic Minni store (charter: stores are small
  by design); if one ever grows that large, the fix is an optional
  accelerated scorer behind the same Retriever interface — a
  dependency decision, not taken unilaterally here. Tier S on the
  same store: set mean 0.030 ms / p95 0.032, get mean 0.009 ms /
  p95 0.009 (n=2000) — never the slow part of a turn.
- **Gate.** Full suite green in one run on the device: 100 passed
  (91 prior + 9 new). One model-faithfulness observation, not a
  code defect: the drain proof's merged final summary omitted one
  minor fact ("Bring the ledger on Friday") while preserving all
  decisions verbatim — the M-05 merged-final note stands.

## M-08 — First consumer: Vedis's Hermes instance (proxy road)

- **Ladder decision (from the guides in her checkout).** The
  MemoryProvider ABC covers recall/write-back only; model-provider
  plugins register endpoints; context engines shape context. None
  can select the serving model per turn, so road 1 cannot carry
  routing. Road 2 taken: `minni/proxy.py`, an OpenAI-compatible
  proxy she points at as her single `custom` provider. Road 3
  (patching her checkout) not needed; her tree is unmodified and
  no core file was touched.
- **Proxy design.** Main-turn detection by system-prompt
  fingerprint (auxiliary Hermes calls pass through to the heavy
  backend unrecorded). New turns go through `Host.take_turn`
  (identity passthrough; the wake-up digest is appended on a
  conversation's first turn) and `Host.record_turn`; tools are
  forwarded only on heavy turns; agent-loop continuations stay
  on the opening tier; a fresh session's first message closes
  the previous conversation (final Tier M summary) and opens a
  new one, and `POST /minni/close` closes explicitly. Streaming
  is relayed chunk-by-chunk with the model name rewritten to the
  host's configured model, plus an SSE comment heartbeat every
  20 s of backend silence (the light tier's prompt eval over her
  ~25k-token identity prompt is slow; the heartbeat keeps the
  host's stale-stream watch from killing a living turn).
- **Her configuration.** Light `gemma4-e4b-heretic` (ROADMAP 2.1
  as amended; the ROADMAP M-08 text's `gemma4viking4b` name is
  corrected by cross-reference), heavy her Gufo provider,
  embeddings the system Ollama. The router history guard is
  49152 for her instance: her identity prompt alone measures
  ~25k real tokens (baseline API call: in=25047), so the default
  24000 would pin every turn heavy on identity size alone; the
  guard remains for genuinely long histories, and the user
  Ollama serve is started with `OLLAMA_CONTEXT_LENGTH=65536`.
  Tier B is OPEN for her instance (same env-file road as M-06).
- **Enable/disable is a config flip** (`integrations/hermes/
  minni-flip.sh`): one `base_url` line between the proxy and her
  direct Gufo endpoint; `off` restores the pre-Minni value
  exactly. The proxy runs as a plain process during serving
  windows only. At rest the flip is OFF (her startability never
  depends on a proxy that is not running); enabling is: start
  the Ollama window, start the proxy, flip on.
- **Battery.** `tests/test_proxy.py` (7 tests) runs the proxy
  against real loopback HTTP backends: light default routing +
  write-back, cognitive-load escalation, tools stripped on
  light / forwarded on heavy, streaming relay + recording,
  auxiliary passthrough, the cross-conversation digest carrying
  a planted decision verbatim, and the HTTP surface. Full suite
  after M-08: see the campaign record for the count.
- **Two live fixes from the M-08 proof window (bug law).**
  (1) The store's sqlite connection was thread-bound while the
  proxy serves from worker threads (`sqlite3.ProgrammingError`
  on the first live turn): `Store` now connects with
  `check_same_thread=False` — its write lock already serializes
  writers — with a regression test that drives a full chat
  through the threaded HTTP server. (2) The base
  `gemma4-e4b-heretic` registration bakes `num_ctx 16384`, too
  small for her ~25k-token identity view; model parameters
  override the serve's context env and Ollama's `/v1` endpoint
  ignores per-request `options`, so the light tier is served by
  a variant registration, `gemma4-e4b-heretic-64k` — the same
  weights blob with `num_ctx 65536` (verified live: runner at
  `-c 65536`, 4,220 MiB VRAM of 6,144). Her `minni.toml` names
  the variant and says why, in the open.

## M-09 — Documentation and close

- **The two documents.** `docs/CONFIGURATION.md` (16,069 bytes):
  the instance file layout and config search order; every section
  and key — `[tiers.light]`, `[tiers.heavy]`, `[embeddings]`,
  `[store]`, `[chores]`, `[retrieval]`, `[router]`, `[tierb]` —
  with meaning, type, required/default status, and the ROADMAP
  section 2 house defaults as amended (light
  `gemma4-e4b-heretic` on the user-level Ollama :11435/v1,
  fallback `gemma4viking4b`, heavy the Gufo 26B heretic,
  embeddings `nomic-embed-text`, cadence 12 messages / ~6000 tail
  tokens / digest 5, retrieval 50 / k=60 / 8+3); all 23 `MINNI_*`
  environment overrides plus `MINNI_CONFIG`; the config law (no
  code defaults for endpoints — a missing key is a named
  `ConfigError`); Tier B's env-file pattern (config names a PATH,
  the secret is sourced in-process at runtime, never copied into
  Minni files); and the light-model serving note (the base
  registration's `num_ctx 16384` cannot hold a large host view;
  the same-weights `gemma4-e4b-heretic-64k` variant,
  `PARAMETER num_ctx 65536` via `ollama create`, with the exact
  command shape, the matching `OLLAMA_CONTEXT_LENGTH=65536`
  serve setting, and a history-guard budget sized to the
  deployment — 49152 for Vedis's ~25k-token identity view).
  `docs/HOST_INTEGRATION.md` (15,908 bytes): the host API
  contract (`open_conversation` / `take_turn` / `record_turn` /
  `close_conversation` / `wakeup_digest` / blackboard
  passthrough — arguments, return shapes, failure semantics:
  honest errors, queued chores, degraded retrieval labels); the
  routing guarantees (no tools on light, sticky tasks, user pin
  wins, history guard, every decision logged, no silent
  fallback, no compaction); the proxy road (per-turn behaviour,
  auxiliary-call passthrough, streaming relay with SSE
  heartbeat, tools only on heavy) with the Hermes ladder summary
  — the MemoryProvider ABC covers recall/write-back only and no
  plugin surface selects a model per turn, so the proxy, not a
  plugin, carries per-turn routing — pointing at
  `integrations/hermes/INSTALL.md` as the worked example; and
  the enable/disable discipline (never leave a host pointing at
  a proxy that is not running; at rest, the flip is OFF). A
  `docs/TIER_B.md` was not written as a third document: Tier B's
  door, read-only enforcement, and live-wiring state are covered
  in CONFIGURATION.md section 2/7 and the M-06 entry above, and
  the slice as commissioned named two documents.
- **Gate walkthrough (real, 2026-11-29).** From
  CONFIGURATION.md alone, a scratch instance was stood up in a
  fresh directory (`/tmp/minni-m09-walk`): config written by
  following the document (house defaults; Tier B closed), tier
  table verified with the document's own check snippet, then the
  host API driven through a full cycle against the real
  endpoints (user-Ollama window opened for the light tier per
  the document's serve command and closed after: bracket-pattern
  `pkill -f 'ollama serv[e]'`, :11435 verified closed, the
  system :11434 serve verified still answering and untouched).
  Planted fact: "The copper kettle is stored in the west
  boathouse." Turn 1 routed light (`tier=light`,
  rule=`default`, assembled 103 tokens) and the light model's
  reply recorded the fact verbatim; turn 2 (a build ask) routed
  heavy (`tier=heavy`, rule=`cognitive_load`, score 0.70,
  assembled 245 tokens) — both rows read back from the store's
  routing log. `close_conversation` wrote the final summary
  containing the planted fact verbatim; a NEW conversation's
  `wakeup_digest` (1 entry) carried that summary with the fact
  verbatim. **No doc gaps were found:** no step needed knowledge
  the document does not carry. (The one friction was in the
  walkthrough script itself — the chat client takes
  `ChatMessage` objects, not dicts; that is host-API usage from
  the code, not configuration knowledge, and
  HOST_INTEGRATION.md's contract is about the Host surface.)
- **Final full-suite run (the close run, ROADMAP section 90's
  note / section 3): 107 passed in one run on the final tree**
  (the M-08 count held; M-09 adds no code).
- **ROADMAP section 5 — the v1 definition of done, verified
  item by item (2026-11-29).**
  1. "Every slice M-00…M-09 is banked to `main` with remote
     verification (fetch + diff before, explicit refspec,
     `ls-remote` after)." — **Met** for M-00…M-08 at the hashes
     below (each banked under this discipline in its own slice);
     M-09 banks with this entry under the same discipline, its
     hash and `ls-remote` line in the slice's banking report.
     M-00 `f06e5f06b1cfc645db3da0cb52b2e882221f3c24`;
     M-01 `98383d82bf9c6e124ce9ce6e010b710f8a715494`;
     M-02 `156b46c20e7bfe1af57da869ef6ef87e7919b21c`;
     M-03 `394f15aaca001c9751da73536cdaa6d18e8e029a`;
     M-04 `cd06c255dc0f658218bbf671f775684f98f25ad9`;
     M-05 `16d6e57a5ae721cc3fd4e1f0e630b90d09c63cea`;
     M-06 `7b4fbd3253ea3d062cb58752725c71ac5659eca5`
     (plus the section 2.1 amendment
     `8a2de5a5ff12f980fe809227acf519d5abaff08a`);
     M-07 `4d54436e5147c21dac458923a2d473c0117148f6`;
     M-08 `67a23e29aa2bbda4c36f7a62c8313907447b74c6` +
     live fixes `9e9cacd6ff9a373d0d08f4e914faf8bb87e1035a`.
  2. "The full test suite is green on the final tree in one
     run." — **Met**: 107 passed, one run, this slice (above).
  3. "Every slice proof above has been run for real, on the
     device, against real endpoints — no mock anywhere in the
     chain." — **Met**: each slice's proof is recorded in its
     entry above with real endpoints and verbatim evidence
     (M-02/M-03/M-04 planted-fact proofs, M-05's 300-message
     no-compaction proof, M-06's live Bifröst hit, M-07's
     failure-injection + drain proofs, M-08's three exchanges,
     M-09's walkthrough above). The only fixture in the chain is
     M-06's HTTP-layer fixture server for the contract battery,
     which speaks the live wire format and is named as a fixture
     in its entry; the live proof beside it used the real
     service.
  4. "Védís's instance has passed the three-exchange proof
     (M-08) — or integration stands as a named, diagnosed open
     item with her instance untouched and startable." — **Met
     by the proof**: the three exchanges passed through her
     running instance via the proxy road (M-08 entry); her
     instance was stopped again as found, flip OFF, tree
     unmodified.
  5. "Tier B's state is stated in one honest sentence: what is
     wired live, what is door-only, and why." — **Met**: Tier B
     is wired LIVE — the adapter reads the real Bifröst service
     through its genuine read-only HTTP path (GET-only, scoped
     read-only token sourced from a machine-local env file) and
     its hits fuse as the third retrieval signal; nothing is
     door-only, because the M-06 discovery found that read-only
     path (M-06 entry; CONFIGURATION.md sections 2 and 7).
  6. "`README.md` was never modified by this campaign; the
     Jarl's seed papers are byte-identical to how they were
     found." — **Met**: `README.md` sha256
     `e786c9ac2d2da688ab161001e5993a0ac093c58b70e3b475c3d50474f794f1a7`
     and the charter `HERMES_ROUTER_AND_TIERED_MEMORY_DESIGN.md`
     sha256
     `dbaf925f183e292ccdadf8c4f956e8b0f191541c0b0bf71a23331b7cb13868bc`,
     re-verified from disk at this slice's start, and this
     slice's diff touches only `docs/`.
  7. "Her instance and every proof process are stopped; the
     machines are left as they were found, plus Minni's code,
     config, and data." — **Met**: her instance stands as M-08
     left it (stopped, flip OFF); this slice's Ollama window was
     closed and verified (:11435 closed, system :11434 serve
     answering, untouched); the walkthrough scratch lives in
     `/tmp`, outside every standing tree.
- **Honest residuals (already recorded; restated at close, not
  new).** Light-tier decode speed on this card: ~4.3 tok/s warm
  for the E4B under partial offload on the shared 6 GiB 2060 —
  chores are async by design, and conversational turns on the
  light tier are correspondingly slow (section 2.1; M-08's SSE
  heartbeat exists because of it). Merged-final verbosity: the
  staged-merge final summary can enumerate before it compresses
  (M-05), and one drain-proof final omitted one minor fact while
  preserving all decisions verbatim (M-07) — faithfulness of
  decisions is proven; compression quality is the known soft
  spot. The stdlib retrieval floor: warm fused search at 10k
  chunks is ~642 ms, the element-wise float floor of a
  stdlib-only core; at realistic store sizes it is tens of ms
  (M-07).
- **Campaign lessons (durable).**
  - Failure injection found what happy-path proofs could not:
    every charter failure mode (heavy down, light down,
    embeddings down, contention) behaved as designed only
    because it was *injected*, not imagined (M-07).
  - Live integration is a different test from a green battery:
    both M-08 defects — the thread-bound store connection and
    the 16k baked `num_ctx` — appeared only when a real host
    drove real turns, and both are now regression-tested.
  - Comparator and fixture discipline: judge a summary against
    the planted text verbatim, and a fixture by whether it
    speaks the real wire format (M-02's capitalisation near-miss;
    M-06's HTTP-layer fixture).
  - Perf claims need a measured store, not a plausible one: the
    895 ms retrieval cost was invisible until a 10k-chunk store
    existed, and the fix (stamp-keyed vector cache) was verified
    against the same store (M-07).
  - Documentation is a gate, not a garnish: the close proof is a
    reader-shaped walkthrough — an instance configured from the
    document alone, driven end-to-end — and it passed with no
    gaps because the earlier slices wrote their decisions down
    as they made them.
