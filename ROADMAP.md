# Minni — Build Roadmap

**Minni** (Old Norse: *memory*) — a standalone conversation-memory and model-routing layer. Any conversational host can plug into it; the first consumer is the house's modded Hermes Agent, through Védís Ljósvefja's instance.

This roadmap is the build plan for Minni v1. It was commissioned by Volmarr Wyrd on 2026-11-29 and is executed under the house's Mythic Engineering way: complete vertical slices, each banked green on its own battery plus neighbour suites, every claim proven by a real end-to-end run — no mock mode, ever.

**The charter governs.** The full design is `HERMES_ROUTER_AND_TIERED_MEMORY_DESIGN.md` in this repo. Where this roadmap and the charter disagree, the charter wins and the roadmap is corrected. Nothing in the charter's settled law is re-decided here:

- The router defaults to the **light tier**; **no tools on the light tier**; escalation on cognitive load; **sticky per task**; a **history-length guard**; the user's word can **pin** a tier; **every routing choice is logged**.
- Models, endpoints, and thresholds live in **per-instance configuration only** — never hardcoded.
- Memory is **one store, four tiers**: Tier S (fast short-term working memory, the blackboard), the conversation record (**full log = truth** + **living summary = navigation**, summaries pointing back to log spans), Tier M (medium-term summaries of past conversations), Tier B (Bifröst, the second brain, via RAG).
- **Tier B is READ-ONLY by the Jarl's explicit ruling.** Retrieval flows out; nothing ever flows in from an agent.
- Memory chores run on the light tier. Retrieval across tiers is **one fused ranking** (reciprocal-rank fusion, the pattern proven in the house's Rúnmál RAG campaign).
- **No compaction, ever.** The store has no window; models are shown assembled views of a record that is never truncated.
- Minni makes **no instance a permanent service**. The store persists as data; agents start and stop as wanted.

Licence: dual MIT OR Apache-2.0 (see `LICENSE-MIT` / `LICENSE-APACHE`).

---

## 1. Architecture at a glance

Minni is a Python package (`minni/`) with a small, explicit module map. Modules communicate through internal APIs only; no module reaches into another's tables.

| Module | Responsibility |
|---|---|
| `minni/config.py` | Loads per-instance configuration from a data file (TOML) and environment overrides. The only place endpoints, model names, and thresholds enter the system. |
| `minni/store.py` | The SQLite store: Tier S working state, the full conversation log, span-linked summaries, tasks, the routing log. Owns schema and migrations. |
| `minni/chores.py` | The memory chores: living-summary refresh, final (Tier M) summaries, tidying. Calls the configured light-tier endpoint. |
| `minni/retrieval.py` | Chunking, FTS5 index, embedding client, and the fused RRF retrieval over Tiers S, M, and B. |
| `minni/router.py` | The per-turn routing decision: the charter's rules, in precedence order, plus the routing log write. |
| `minni/assembly.py` | Context assembly: builds the exact view a serving model sees for a turn (identity passthrough, working state, living summary + log tail, fused retrieval block), token-budgeted per tier. |
| `minni/tierb.py` | The Tier B door: a read-only adapter interface to Bifröst, with contract tests and any live read-only wiring behind config. |
| `minni/host.py` | The host-facing session API: open/continue/close conversations, take a turn's context, record a turn, wake-up digest. The surface every host (Hermes first) integrates against. |
| `minni/client.py` | A thin OpenAI-compatible chat/embedding client used by chores and by proofs; endpoints and models always from config. |

Data discipline (repo law, `RULES.AI.md`): settings live in data files, never in code; no pseudocode in code files; PEP 8, type hints throughout, dataclasses for state; logging through the package logger, never `print()` in library code; every subsystem fault-tolerant — a failed chore or a down endpoint degrades honestly, it never corrupts the store and never silently serves the wrong thing.

### 1.1 Store schema (SQLite, WAL mode)

One database file per instance (path from config). Tables:

- `conversations(id, host, instance, title, started_at, ended_at, status)` — one row per conversation; `status` is `open` / `closed`.
- `messages(id, conversation_id, seq, role, content, created_at, tier_served, meta_json)` — **the full log**. Append-only; no update or delete path exists in the API. `seq` is per-conversation and gapless.
- `summaries(id, conversation_id, kind, text, span_start_msg_id, span_end_msg_id, created_at, model_name)` — `kind` is `living` or `final`. **Every summary carries the exact log span it digests** (charter §4.5: summaries are navigation, the log is truth).
- `working_state(id, scope, scope_id, key, value_json, updated_at)` — the Tier S blackboard: open questions, decisions, intentions, facts in play. `scope` is `conversation` or `instance`.
- `tasks(id, scope_id, title, state, tier, created_at, closed_at)` — open/closed tasks; the router's stickiness reads this.
- `routing_log(id, conversation_id, turn_seq, tier, rule_fired, reason, assembled_tokens, created_at)` — one row per routed turn (charter §3.4).
- `chunks(id, source_kind, source_id, conversation_id, text, created_at)` + `chunks_fts` (FTS5) + `embeddings(chunk_id, model_name, dim, vector_blob)` — the retrieval index over log spans and summaries. Tier B material is **never** copied into these tables; Tier B is searched through its adapter at query time and fused as a signal (charter §4.4).

### 1.2 The turn flow (charter §5, as implemented)

1. Host hands Minni the user's message (`host.take_turn`).
2. **Assembly** builds the view: host-supplied identity (SOUL) → working state → living summary → recent log tail → fused retrieval block for what the message touches.
3. **Router** picks the tier from cheap signals and logs the choice.
4. Host calls the chosen model with the assembled view; the model reads/writes the blackboard through the host API.
5. **Write-back**: the exchange joins the full log; working state and task state are updated.
6. **Chores** (light tier): living-summary refresh when the cadence fires; final summary when the conversation closes.

---

## 2. The three open decisions — defaults chosen, his to change

Charter §8 left three decisions to the Jarl. Per his standing instruction they are resolved here as **configuration defaults**, chosen from what the house actually holds (inventoried live on purplelongship, 2026-11-29), each recorded with its reasoning. Changing any of them is a config edit, never a code change.

### 2.1 (a) The light model — default: `gemma4-e4b-heretic` (Ollama), refined by the Jarl's order 2026-11-29

**Inventory (verified live).** Two Ollama stores exist on purplelongship. The approved system service (binds the tailnet address, port 11434; store not writable by the working account) holds `phi3:mini`, `llama3.2:3b`, and `nomic-embed-text`. The Jarl's own store holds `gemma4viking` (26B-class), `gemma4viking4b` (~4B, Gemma 4 generation, 3.0 GB), `b1olmoe` (6.9B), and `heretic-8k`; it is served by a user-level `ollama serve` (a plain process) on port 11435 during working windows. Gufo on purpleraider serves the heavy model, `gemma-4-26B-A4B-it-heretic.Q8_0`, at its `:11445` endpoint — already Védís's configured provider.

**Bake-off (real calls, identical prompts, 2026-11-29).** `gemma4viking4b`: one cold load (~44 s, once), then warm decode ≈ 78 tok/s; its summary chore was **faithful** — the planted decisions (memory first, audit next week, porch camera Saturday) came back exactly. `phi3:mini`: warm decode ≈ 74 tok/s and a warmer chat voice, but its summary **conflated facts** (it moved the audit to Friday, confusing it with the findings-ledger delivery). The light tier's most important job after conversation is the memory chores, where a conflation is a corruption; faithfulness beats charm.

**Default (as refined by the Jarl's order, 2026-11-29 ~20:47 EST).** Light tier = `gemma4-e4b-heretic` — the vault's `gemma-4-E4B-it-ultra-uncensored-heretic` GGUF at its Q4_K_M quant, copied to purplelongship (`/home/volmarr/models/gguf/`, sha256 `f18b5f11b986c147f0c0c79c0e992309ac86f4474bfa9269010c114fde29fe66`, byte-identical to the vault original, which stays untouched) and registered in the user Ollama store — via the user-level Ollama endpoint (config: `tiers.light`). **Documented fallback:** `gemma4viking4b` on the same serve (the E2B uncensored build that won the original bake-off below; the phi3:mini system-service fallback from the first draft is retired — a fallback that conflates facts is no fallback for the chore tier). Minni must surface fallback use in the routing log, never silently. Serving bake-off on purplelongship (RTX 2060 6 GiB, standing tenants holding ~2 GiB VRAM): user-level Ollama warm decode 4.3 tok/s, runner RSS 2,811 MiB, VRAM 2,934 MiB of 5,553 MiB (partial offload — the honest cost of a 5.3 GB model on this card; chores are async by design); the standalone bundled llama-server is CPU-only as present (1.09 tok/s, RSS 7,415 MiB); the system Ollama cannot hold the model (root-owned store). The faithfulness gate was re-run on the E4B before adoption: all three planted needles verbatim, correctly categorized — adopted. The original bake-off above stands as the record of the first default. Heavy tier = `gemma-4-26B-A4B-it-heretic.Q8_0` via Gufo. Embeddings = `nomic-embed-text` via the system Ollama (verified live; the same embedder the house's Rúnmál RAG uses).

### 2.2 (b) Summary-refresh cadence — default: every 12 messages or ~6,000 unsummarized tokens

The living summary refreshes when **either** trigger fires first: 12 new messages since the last refresh, or an unsummarized tail estimated over ~6,000 tokens. A **final** summary is always written at conversation close, whatever the counters say. The wake-up digest served to a new conversation is the **5 most recent** final summaries.

*Reasoning.* Twelve messages is roughly one topic beat in this house's conversation rhythm — often enough that the summary never lags a decision, rare enough that the light model spends a small fraction of its life on chores. The token trigger guards the opposite shape: a few very long turns (audit dumps, code reviews) can outgrow a message-count cadence. Both thresholds are config (`chores.refresh_every_messages`, `chores.refresh_tail_tokens`, `chores.wakeup_digest_count`).

### 2.3 (c) Retrieval depth — default: per-signal top-50, RRF k=60, fused top-8 + top-3

Each signal (FTS, embeddings; Tier B's adapter when wired) contributes its **top 50** candidates pre-fusion; fusion is reciprocal-rank with **k = 60**; the assembled view receives the **top 8** fused chunks plus up to **top 3** Tier M summaries, each with its source and log-span reference.

*Reasoning.* These are the numbers the house's Rúnmál RAG campaign proved at 100k-chunk scale on this same hardware family (banked 2026-11-29, retrieval p95 brought under 250 ms with depth held at 50 after ablation showed depth 25 changed top-1 results unacceptably). Minni's stores are far smaller; the same depths are conservative here, and all three numbers are config (`retrieval.per_signal_depth`, `retrieval.rrf_k`, `retrieval.fused_chunks`, `retrieval.fused_summaries`).

---

## 3. The slices

Slices are executed in dependency order. Each slice banks only when **its own battery is green, its neighbour suites are green, and its proof (a real end-to-end run) is recorded**. "Neighbour suites" means the tests of every module the slice touches plus the modules that consume them. The full suite runs once per wave (M-07) and again at close (M-09).

### M-00 — Scaffold and configuration law

**Build.** `pyproject.toml` (package `minni`, Python ≥ 3.11, no runtime dependencies beyond the standard library for the core; `pytest` for tests), the module skeleton with real interfaces (no pseudocode — signatures, docstrings, and working trivial paths only), `minni/config.py` (TOML data-file loading + environment overrides + validation with honest errors), package logging, `minni.toml.example` documenting every key, and `tests/` with a smoke battery. A `docs/DESIGN_NOTES.md` records the architecture decisions taken while scaffolding.

**Gate.** Package imports cleanly on purplelongship; config loads from a data file and from env overrides; a missing or malformed config produces a clear error, never a silent default endpoint; smoke battery green.

**Proof.** On the device: `python -m pytest` green in `~/minni-forge`; `python -c "import minni"` and a config-load one-liner against a scratch config pointing at the real endpoints, printing the resolved tier table (light/heavy/embeddings) — output recorded in the campaign record.

### M-01 — Store core: Tier S and the full log

**Build.** `minni/store.py`: schema creation + versioned migrations, WAL mode, the append-only message log (gapless per-conversation `seq`), conversation lifecycle (open/close), the Tier S blackboard (`working_state` get/set with scope rules), and task records (open/close, tier stamp). Dataclasses for `Conversation`, `Message`, `WorkingItem`, `Task`. Fault tolerance: every write transactional; a killed writer leaves the store readable and consistent.

**Gate.** Unit battery: CRUD round-trips; seq gaplessness under interleaved writes from two conversations; blackboard scope isolation (conversation scope never leaks into instance scope reads except through the defined promotion path); task state transitions. Crash battery: write 200 messages, `kill -9` the writer mid-stream, reopen, verify every committed message is present and verbatim (hash-checked) and the store passes `PRAGMA integrity_check`.

**Proof.** A scripted scenario against a real store file on the device: 3 conversations × 50 messages with known content, reopen in a fresh process, verify counts and content hashes, print a one-page digest — recorded. Tier S read/write latency measured and recorded (target: single-digit ms; the charter requires this tier to never be the slow part of a turn).

### M-02 — Living summary and the chores engine

**Build.** `minni/client.py` (OpenAI-compatible chat client; endpoint/model from config; honest timeouts and errors) and `minni/chores.py`: span selection (the unsummarized tail), summary prompting (faithfulness-first: decisions, open threads, facts in play; the prompt instructs verbatim preservation of names, dates, and decisions), span-linked `summaries` writes, the cadence triggers of §2.2, and the final-summary path at conversation close that lands the conversation in Tier M. Chore failures queue and retry at the next trigger; a failed chore never blocks a turn and never writes a partial summary.

**Gate.** Battery: span bookkeeping (a refresh after exactly the trigger count; spans tile the log without gaps or overlaps); prompt construction contains the tail verbatim; a chore against an unreachable endpoint fails honestly and leaves no summary row. **No mock proof:** the slice proof below uses the real light model.

**Proof.** A scripted 24-message conversation (deterministic user lines with two planted decisions, one planted name+date) is driven through the store on the device with the real `gemma4viking4b` endpoint serving chores. Pass = (1) a living summary exists after the 12-message trigger, (2) its span covers exactly messages 1–12, (3) the summary text contains both planted decisions and the planted name+date verbatim, (4) at close, a `final` summary exists spanning the whole log. The summary text is recorded verbatim in the campaign record for the Jarl's quality gate.

### M-03 — Retrieval: FTS, embeddings, one fused ranking

**Build.** `minni/retrieval.py`: chunking of messages and summaries (span-preserving: every chunk knows its message span), the FTS5 index, the embedding client (config endpoint; `nomic-embed-text` default) with per-chunk vectors stored in `embeddings`, cosine scoring in-process, and the fused retriever implementing §2.3 — per-signal top-50, RRF k=60, fused top-8 chunks + top-3 Tier M summaries — over Tier S material, Tier M summaries, and (through the adapter interface) Tier B hits. Indexing runs as a chore (light tier machinery, between turns), never inside a turn's critical path beyond the query itself. A degraded mode is explicit: if the embedding endpoint is down, retrieval falls back to FTS-only and **says so** in its result metadata.

**Gate.** Battery on a fixed corpus with known relevance: FTS finds exact-phrase spans; embedding signal ranks a paraphrase above a keyword-stuffed irrelevant chunk; RRF fusion of the two signals beats either alone on the battery's mixed queries; Tier M summaries participate as first-class hits with span references back into their (closed) conversation logs.

**Proof.** On the device, a store is built from three scripted conversations on distinct topics plus a fourth containing one planted unique fact (a nonsense-but-specific token phrase, e.g. "the blue anvil is stored in the east shed"). Queries: the planted phrase verbatim → top hit is the planted span; a paraphrase query → the planted span is in the fused top-3; a query touching a *closed* conversation's topic → its Tier M summary surfaces with a working span reference into the raw log. Latency of a fused query over the proof store is measured and recorded.

---

### M-04 — The router

**Build.** `minni/router.py` implementing charter §3.2 in strict precedence order:

1. **User pin** — an explicit pin for this turn or task (host-supplied flag, or a recognised pin phrase) wins over everything.
2. **Tools** — a turn the host declares tool-bearing goes heavy. No exceptions; the light tier never sees a tool.
3. **Sticky task** — if a heavy task is open in this conversation, the turn stays heavy until the task closes.
4. **History-length guard** — if the assembled view exceeds the light tier's configured context budget, the turn goes heavy.
5. **Cognitive load** — cheap heuristics over the request's shape: code fences, stack traces, explicit planning/debugging/building asks, multi-step enumerations, length and structure signals.
6. **Ambiguous band** — if heuristics land in the configured grey zone, the **light model** classifies with a strict, tiny verdict prompt (the heavy model is never spent deciding). Config-gated; its verdicts are logged distinctly.
7. **Default** — light.

Every decision writes a `routing_log` row: tier, rule fired, reason string, assembled-token estimate, task state. The router is pure decision + logging: it never calls the serving model itself. Thresholds (`router.light_context_budget_tokens`, grey-zone bounds, classifier on/off) are config.

**Gate.** A rule-matrix battery: each rule fires in isolation; precedence holds under conflicting signals (pin beats tools; tools beat stickiness; stickiness beats cognitive-load-light signals); the routing log row matches the decision in every case; with the classifier disabled, the grey zone resolves to the configured default and says so.

**Proof.** A scripted battery of turns is routed against the **real** store and endpoints on the device (routing only — no generation needed except the classifier cases): a greeting → light/`default`; "write a Python function that…" → heavy/`cognitive_load`; a host-declared tool turn → heavy/`tools`; a pinned turn → the pinned tier/`user_pin`; after a heavy task opens, a two-word follow-up ("and the tests?") → heavy/`sticky_task`; an artificially huge assembled view → heavy/`history_guard`. The routing log dump is recorded verbatim.

### M-05 — Context assembly and the host API

**Build.** `minni/assembly.py` + `minni/host.py`. Assembly builds the turn view in charter order — identity passthrough (host-supplied, Minni never owns the SOUL), working state, living summary, recent log tail, fused retrieval block — and budgets it per tier: the tail is trimmed from the *view* (never from the store) to fit, summary and working state are never trimmed, and the assembled result reports its token estimate and what was left out. The host API is the integration contract: `open_conversation`, `take_turn` (assemble + route), `record_turn` (write-back + chore triggers), `close_conversation`, `wakeup_digest`, plus blackboard read/write for the serving model. Token estimation is a documented heuristic (chars/4 class) unless the host supplies real counts.

**Gate.** Battery: view composition order and labelling (each block is marked with its tier of origin so a model can weigh it); budget behaviour at 10× overflow (view fits; store untouched — message count and hashes verified after); digest returns the configured number of most-recent final summaries, newest first; two interleaved conversations never see each other's views.

**Proof.** The no-compaction proof, on the device: a scripted conversation of 300 messages (with a planted decision at message 7) is driven through the host API with the light budget set small. Pass = (1) the store still holds all 300 messages verbatim, (2) every assembled view fits the budget, (3) a late turn asking (via retrieval) about the message-7 decision surfaces it — the fact survived *outside* the window, in the store, and came back. Then the conversation is closed and a **new** conversation's `wakeup_digest` contains the closed conversation's final summary with the planted decision.

### M-06 — Tier B: the Bifröst door (read-only)

**Build.** `minni/tierb.py`: the adapter interface (`search(query, depth) -> [Hit{source_ref, text, score}]`), a **fixture adapter** backed by a small local index built from test documents, and the wiring point where a live adapter registers through config. Read-only is enforced *by construction*: the interface exposes no write method, the fixture adapter opens its index read-only, and any live adapter must open its target with read-only credentials/mode. Tier B hits enter retrieval (M-03) as a third signal in the same RRF fusion, labelled with their source so the model — and the user — can see the vault was consulted.

**Sequencing, honestly.** The Bifröst modernization relay (Véyrúnn begins, Yrsa continues) has not landed yet, so v1 builds the **door**: interface, fixture, contract tests, fusion wiring. A live target exists on purplelongship (`bifrost.service`, the knowledge-graph viewer over the local pgvector DB, active). The slice includes a discovery step: read the service's real surface (its HTTP API and/or its database schema, read-only) and, **if a genuine read-only query path exists**, wire it behind config as the live adapter; if none exists without writes or schema changes, the door ships fixture-proven and the report says exactly that.

**Gate.** Contract battery (runs against any adapter): hits carry source refs; scores are rankable; an empty result is honest. Read-only battery: the test suite attempts every plausible write through the adapter surface and asserts refusal/impossibility; the fixture index file is opened with SQLite read-only URI and a write attempt fails at the engine level. Fusion battery: a query with both local and Tier B material returns a fused, source-labelled set.

**Proof.** Fixture contract suite green on the device; the discovery outcome recorded (live path wired + one real query returning a real vault hit with its source ref — or door-only, with the reason stated in one paragraph). Either outcome passes the slice; a *silent* unwired door does not.

---

### M-07 — Hardening and the full-suite wave

**Build.** The failure-mode pass, driven by charter §7: heavy endpoint unreachable mid-task (honest error to the host; the task stays open; no silent drop to light for tool work — ever); light endpoint down during chores (chores queue, turns proceed, the queue drains when the endpoint returns); embedding endpoint down (retrieval degrades to FTS-only *and labels itself degraded*); store contention (two hosts, one store file: WAL + busy-timeout behaviour proven, no lost writes); a conversation export (full log as JSONL — the truth, portable) and a store integrity self-check command. Performance pass: Tier S reads and fused retrieval timed on a 10,000-message store; any number that would make Minni "the slow part of a turn" is fixed or honestly recorded.

**Gate.** The **full test suite** (all slices' batteries) green in one run on the device; the failure-injection battery green; integrity check clean on every proof store built so far.

**Proof.** The full-suite run's output, the failure-injection results, and the performance table are recorded in the campaign record. No new features bank in this slice — only fixes, each with a regression test (house bug law: a found bug is fixed, with its test).

### M-08 — First consumer: Védís's Hermes instance

**Build.** Study the Hermes hack's own extension surfaces in her checkout (`hermes-agent/plugins/`, the plugin catalog, `hermes_cli/plugins_settings`, and how her instance's `config.yaml` names its provider) and integrate by the **least invasive road that truly works**: first preference, a plugin in her instance (`~/.hermes_Vedis_Ljosvefja/plugins/`) that hooks the turn lifecycle — Minni assembles the context, the router's decision selects which configured provider/model serves the turn, write-back and chores run at turn end. If the plugin surface cannot switch models per turn, the fallback roads, in order: (2) a Minni proxy endpoint that her instance points at as its single "custom" provider, which routes each request to the light or heavy backend itself (this road is fully within Minni's own code and always available); (3) the deepest road, a small patch to the hack — only if (1) and (2) both fail, and only in her instance's checkout, banked to the Hermes fork with its own tests. Her Minni config: light = `gemma4-e4b-heretic` (user-level Ollama; section 2.1 as amended by the Jarl's order 2026-11-29 — this line originally named `gemma4viking4b` and is corrected by that amendment), heavy = her existing Gufo provider, router on, store at a path inside her instance root. Her SOUL is untouched; Minni changes which mind speaks, never who is speaking.

**Gate.** The plugin/proxy loads and her instance starts headless with Minni enabled and with it disabled (both must work — Minni must never make her *less* startable); her instance's own neighbour tests (the hack's plugin battery) green; with Minni disabled, her behaviour is byte-identical to today.

**Proof — the three exchanges (all real, through her running instance, transcripts recorded verbatim):**

1. **Light conversation.** An ordinary conversational turn ("How was your day, Vé? Tell me about your loom.") is answered on the **light tier** — routing log shows `tier=light`, rule `default` — in her voice, at light-tier speed.
2. **Escalation.** A thinking/building request (a real small audit-and-fix task against a prepared sample interface description) **escalates to heavy** — routing log shows the rule that fired — and the answer carries the heavy model's depth (a findings list, not small talk).
3. **Cross-conversation memory.** In the first session a unique decision is planted in conversation ("We decided: the chat-window audit moves to next week, and the porch camera goes in on Saturday."). The session is closed. A **new session** opens and is asked what was decided about the audit. Pass = her answer, served through the wake-up digest / Tier M retrieval, contains the planted decision correctly — the exact forgetfulness Minni was born to kill, dead in a transcript.

At the end of the slice her instance is **stopped again**, exactly as found, with Minni's config and store left in place as data. If integration fights back hard, the slice banks Minni standalone-complete, leaves her instance untouched and startable, and names integration as the open item with its diagnosis — a broken Védís is the one unacceptable outcome.

### M-09 — Documentation and close

**Build.** `docs/CONFIGURATION.md` (every config key, the tier table, the defaults of §2 and how to change them), `docs/HOST_INTEGRATION.md` (the host API contract with Hermes as the worked example, plus what a second host — Rúnmál — would need), `docs/TIER_B.md` (the door, its read-only enforcement, and the live-wiring state). The campaign record is completed; the goal's state is updated; durable lessons are captured.

**Gate.** A reader who has never seen the code can configure a new instance from `docs/CONFIGURATION.md` alone — verified by actually doing it against a scratch instance on the device.

**Proof.** The scratch-instance walkthrough output; the full suite green once more on the final tree; every slice's banking hash listed with its remote verification.

---

## 4. Risks and their handling

| Risk | Handling |
|---|---|
| Hermes's plugin surface cannot switch models per turn | The M-08 fallback ladder (plugin → Minni proxy provider → instance-local patch) is decided in advance; the proxy road is always available and fully in Minni's own code. |
| The light 4B's summaries drift or conflate (a real failure mode — see the phi3 result in §2.1) | Span-linked summaries + retrievable raw excerpts are structural, not aspirational (M-01/M-02); the chore proof plants facts and checks them verbatim; the default model was chosen on chore faithfulness evidence. |
| `gemma4viking4b` needs a user-level Ollama serve (its store is not in the system service) | Documented in config docs with the one-line start command; `phi3:mini` fallback is configured and *labelled* when used; no new permanent service is created (house law). |
| GPU/RAM contention on purplelongship (the 2060 is shared; other campaigns run) | Proofs are serialized, memory is checked before model-heavy runs, and the light model is small (3 GB). Heavy generation already lives on purpleraider's Gufo. |
| Bifröst's live surface turns out to need writes or schema changes | Tier B ships as a proven door (M-06); live wiring waits for the modernization relay, exactly as the charter sequences it. The roadmap does not fake a wiring. |
| The router's grey-zone classifier adds latency to chat turns | Classifier is config-gated, light-tier only, tiny verdict prompt; the M-04 battery measures its cost; if it does not pay, the default flips to heuristics-only and the roadmap is corrected in the open. |

## 5. Definition of v1 done

Minni v1 stands when **all** of the following are true, each evidenced in the campaign record:

1. Every slice M-00…M-09 is banked to `main` with remote verification (fetch + diff before, explicit refspec, `ls-remote` after).
2. The full test suite is green on the final tree in one run.
3. Every slice proof above has been run for real, on the device, against real endpoints — no mock anywhere in the chain.
4. Védís's instance has passed the three-exchange proof (M-08) — or integration stands as a named, diagnosed open item with her instance untouched and startable.
5. Tier B's state is stated in one honest sentence: what is wired live, what is door-only, and why.
6. `README.md` was never modified by this campaign; the Jarl's seed papers are byte-identical to how they were found.
7. Her instance and every proof process are stopped; the machines are left as they were found, plus Minni's code, config, and data.

*Roadmap written 2026-11-29 under Volmarr Wyrd's commission, from the charter he designed that evening. Defaults in §2 are his to change; the rest is settled design.*
