# Sága's repository improvement ideas

Sága | RuneForgeAI Research Skald

Cumulative daily proposals for this repository only. Source pins indicate the reviewed historical revision where recorded, not the current implementation. These are proposed changes and checks, not evidence that tests ran or changes were made. Empty lists mean no qualifying proposal in that review.


## 2026-12-16

Head `16bb1910`; scope: founding design in README, runtime code not sampled.

1. The Router: codify designed route outcome as schema (selected, fallback, unavailable); validate three synthetic turn fixtures.
2. How a Turn Flows: add conformance examples that distinguish missing recall from no matching memory; compare expected state traces.


## 2026-12-17

Historical source pin not recorded in surviving report.

1. minni/host.py: Make close idempotent by contract so context managers and manual shutdown can coexist; exercise both orders with fake backends.
2. minni/host.py: Provide a typed view of tier_table to consumers while retaining the current projection; compare serialized light/heavy entries.
3. minni/host.py: Add a per-turn diagnostic reason code to identify route and fallback without prompt text; replay forced-tier and degraded backend fixtures.
4. minni/host.py: Separate take_turn timing by route, provider and store phases; an injected fake clock should verify the accounting.
5. minni/host.py: Add contract tests for record_turn after close_conversation; preserve a predictable error category rather than an ambiguous store failure.
6. minni/proxy.py: Add a configurable limit for remembered system-text fingerprints; test that repeated recent fingerprints still classify correctly after retention pressure.
7. minni/proxy.py: Version the system-text classification heuristic in status; assert that old diagnostic consumers can still read their keys.
8. minni/proxy.py: Cover heartbeat behavior with a fake delayed stream; verify no heartbeat after completion and no duplicate terminal marker.
9. minni/proxy.py: Give close_current an explicit empty-conversation fixture and assert no spurious summary or extra open event.
10. minni/proxy.py: Add multipart message_text fixtures with empty spans and non-text parts; verify text order and graceful omissions.


## 2026-12-18

Historical source pin not recorded in surviving report.

1. Host.open_conversation: return a named lifecycle result with creation/resume reason; verify old callers keep using the same ID.
2. Host.close_conversation: distinguish unchanged prior summary from newly materialized summary; test closing twice.
3. Host.take_turn: capture routing latency separately from retrieval time; check with injected synthetic delays.
4. Host.record_turn: add a stable correlation identifier shared with context assembly; verify two successive turns stay distinct.
5. Host.wakeup_digest: formalize newest-first and tie order; test repeated calls on timestamp ties.
6. Host.set_working/get_working: express stored absence separately from an empty stored value; test round-trip distinctions.
7. ProxyCore._stream: attach explicit terminal markers to normal and interrupted fixture streams to make partial output apparent.
8. ProxyCore._collect: share content assembly fixtures with streaming mode; compare results using identical synthetic frames.
9. ProxyCore._is_main_turn: separate routing clues from decision logging; snapshot main and auxiliary explanations.
10. message_text: specify deterministic output for mixed text and nontext content; compare an ordered multipart fixture.


## 2026-12-19

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. Sections and keys: add a minimal valid example matrix per deployment mode and parse the examples as fixtures.
2. Environment overrides: document precedence when the same non-sensitive setting is set through two mechanisms; check an explicit conflict fixture.
3. The config law: distinguish aliases from unknown keys in an example diagnostic; verify the expected resolution path.
4. Context-width note: add guidance to record context budget and observed truncation independently; validate the example on an inert transcript.


## 2026-12-20

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. Host Integration Guide, close_conversation: add a worked failure/retry example with a fake light endpoint, asserting reads stay possible after summary failure and exactly one summary exists after retry.
2. Host Integration Guide, take_turn: show independent changes to history-guard and per-turn view budget, then use fixture cases proving that changing one does not silently change the other's semantics.
3. Host Integration Guide, record_turn: document two independent turns with different tier_served values and show the label applied to both rows of each exchange; check against a toy conversation export.
4. Host Integration Guide, Blackboard passthrough: specify coexistence of the same key under conversation and instance scopes, and verify that reading one does not return the other.
5. CONFIGURATION.md, tiers: give optional-field defaults a documentation parity check against the public loader, with one intentionally outdated default as a test fixture.


## 2026-12-21

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. For CONFIGURATION.md’s embeddings section, define a controlled migration when embedding model or vector width changes, preserving originals; fixture a stale index and require re-indexing rather than mixed-space scoring.
2. For CONFIGURATION.md’s chores section, document missed-run behavior after sleep or restart to avoid a burst of catch-up work; simulate a fake clock skipping three intervals.
3. For HOST_INTEGRATION.md conversation lifecycle, distinguish an absent conversation from an archived/readable one in the host’s response contract; exercise read and append outcomes in a synthetic fixture.
4. In HOST_INTEGRATION.md’s turn flow, make provider-unavailable and input-invalid distinct surfaced outcomes so retry controls behave predictably; check both against fake endpoints.


## 2026-12-22

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. In Host.__init__ and close, specify ownership of injected Store separately from a store created internally, so closing a temporary host does not invalidate another host using a shared object; test two mock hosts sharing one store.
2. In Host.wakeup_digest, query only the requested newest final summaries rather than retrieving all before slicing, minimizing database transfer on a long-lived history; compare ordering and identifier coverage against the existing list reference.
3. In Host.wakeup_digest, exploit an explicit zero count by returning before querying summaries, keeping an intentionally empty digest cheap; assert zero store calls for this setting with a spy.
4. In Host.record_turn, add a single exchange transaction boundary for user and assistant records, distinguishing durable exchange from optional indexing work; inject a harmless store failure between append calls and check recovery exposes neither a falsely complete nor duplicate exchange.
5. In Host.record_turn, distinguish working-state update failures from ordinary chore failures in an outcome receipt, so clients know which part of the turn needs retry; test a fake store rejecting an update after recording the exchange.
6. In Host.take_turn, use a reusable assembled retrieval snapshot for both the routing probe and heavy-serving view, so those views do not come from two different evidence reads; simulate a retriever that changes result on its second invocation.
7. In Host.take_turn, add a fixture proving an explicit empty per-turn identity is different from omitted identity when the host has a default; inspect both assembled views with a fake model-independent assembler.
8. In Config.tier_table, expose provenance of the resolved tier model and endpoint (file versus environment override) in a separate diagnostic projection without exposing credentials; compare synthetic override and nonoverride configurations.


## 2026-12-23

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. In Store._write_txn, ensure transaction cleanup when COMMIT itself raises, not only when the transaction body raises; use a mocked connection and verify the next ordinary write begins from a clean state.
2. In Store.add_summary, verify span ordering through the messages' conversation sequence numbers, so reversed endpoints cannot appear to describe a meaningful historical span; test forward, equal and reversed endpoints.
3. In Store.get_messages, reject negative limits if only bounded result retrieval is intended, because SQLite interprets negative LIMIT as unlimited; compare zero, positive and negative fixture calls.
4. In Store.list_conversations, validate status filter against the actual enumerated states, distinguishing invalid filters from empty valid result sets; test a misspelled status and a valid empty database.
5. In Router._decide, capture task state once per routing operation and keep logging tied to that snapshot, so a subsequent concurrent task change cannot alter the reasoning recorded for the decision; use a mock store that changes between calls.
6. In build_classifier_prompt, make truncation explicit in a classifier diagnostic so callers can tell whether the verdict considered a full request or only its leading characters; test short and over-limit text using a stub classifier.
7. In cognitive_load_score, make weights and fired signal identifiers part of a versioned classifier contract; replay a compact fixed corpus when changing weights so routing shifts are visible separately from serving-model changes.


## 2026-12-24

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. In conversation_jsonl, add a row-iterator API alongside the existing string return so a large export need not retain every serialized line as two copies; compare iterator bytes to the existing synthetic short conversation fixture.
2. In main export, stage an output file and replace it only after successful serialization and write, preserving an existing export when a fixture writer fails midstream.
3. In check_store, distinguish the integrity check not returning a verdict from a genuinely clean verdict, so an empty backend result cannot be presented as established clean; test stub verdict sets with one OK row, no rows, and multiple problem rows.
4. In StoreCheck, add an additive structured problem representation with invariant code and affected row identity, avoiding parsing diagnostic prose; verify equivalent existing summary output for a synthetic broken summary reference.
5. In check_store, use a consistent read snapshot for conversations, messages and summaries if the storage API allows concurrent mutation, so a newly appended fixture record cannot be counted differently by successive queries; use a two-connection synthetic database with a controlled writer.
6. In main, expose a JSON check-output option without changing the existing human summary, allowing automated maintenance tools to consume the established verdict and counts; compare clean and intentionally inconsistent fixtures.
7. In conversation_jsonl, give the first record an additive format revision with compatibility documentation, so import tools can recognize future changes independently of SQLite schema; verify old-format readers ignore the additional field.
8. In check_store, detect the first missing sequence by walking the ordered message stream and include expected and actual adjacent values, rather than only the first five sequence numbers; test a gap late in a harmless synthetic conversation.


## 2026-12-25

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. In assemble_view, compute the retained suffix using cumulative rendered-character counts rather than repeatedly rendering the entire view and shifting the oldest line, maintaining exact budget parity on a synthetic long transcript.
2. In assemble_view, render retrieval body once per result while retaining the same labelled block across trimming passes; compare output and metadata-call counts using a spy search result.
3. In AssembledView, expose an additive accounting field for delimiter/header overhead separate from individual block estimates so callers understand why summed rounded block counts can differ from the whole-view estimate; check a tiny two-block sample.
4. In Assembler.assemble, clarify how a caller explicitly requests the unbounded behavior of assemble_view when None currently selects the default configured limit; test omitted, explicit unbounded, and zero budget on inert fixtures.
5. In assemble_view, return an explicit reason for over_budget describing whether fixed information alone or another declared constraint determined the outcome; compare fixed-only and ordinarily trimmed synthetic inputs.
6. In _summary_body, report an unavailable summary span as an evidence-quality diagnostic rather than allowing a missing endpoint to obscure the rest of the view; use a fake store with a missing referenced message and valid tail.
7. In _working_body, centralize rendering of a value using JSON-compatible structured text and document handling of unsupported objects; test a synthetic ordinary nested value and an invalid store fixture without touching real stored state.
8. In Router._classify, use the documented exact verdict boundary, rather than prefix acceptance, for stable evaluation of classifier quality; test valid normalized labels and a synthetic additional-word verdict.


## 2026-12-26

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. In _working_body, explicitly mark a duplicated key across conversation and instance scopes as two scoped observations rather than a merged fact, allowing the host to explain why both appear; check same key with two synthetic values.
2. In _retrieval_body, add a rendering receipt with source count by tier so metadata distinguishes no hits from hits that cannot be rendered; test an empty result and a result with an unavailable body.
3. In Router.route, distinguish classifier disabled by configuration from configured classifier without a client in the fallback reason, reducing troubleshooting ambiguity; compare two fake configuration/client combinations.
4. In Router._classify, retain a structured reason category for invalid verdict or transport failure rather than embedding the entire reply or exception in a durable reason string; test synthetic malformed and failed responses and verify no response body remains.
5. In estimate_tokens, add an optional estimate-policy identifier to the assembled metadata, allowing budget comparisons to remain interpretable after a tokenizer is swapped; compare the heuristic and a supplied deterministic estimator for a non-ASCII fixture.


## 2026-12-27

Default branch `main` at [`16bb19104a51`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/16bb19104a5142c4144455330afe2f9944f68aa9); active.

1. In chores.py tail_tokens, return a separate estimated-token basis/version for diagnostic views so future tokenizer changes do not silently compare unlike estimates; compare two synthetic estimator adapters on the same messages.
2. In chores.py merge_summary_texts, report number of merge levels and number of input spans per level independently of emitted summary content; verify a three-level mocked merge produces the expected trace without retaining text in diagnostics.
3. In chores.py should_refresh, add a truth-table test for exact message and token thresholds simultaneously and each independently, safeguarding the intended refresh policy against a conjunction replacing the disjunction.
4. In tierb.py BifrostTierBAdapter.search, classify malformed hit records and expose only aggregate skipped counts so an apparently empty result distinguishes no matches from decoding failure; compare two mocked responses with identical empty usable output.
5. In tierb.py DisabledTierBAdapter.search, expose an explicit disabled reason distinct from a working empty result at the adapter contract boundary; test downstream diagnostics without using any endpoint.
6. In tierb.py _parse_env_file, define whether duplicate names are rejected or last entry wins, with a diagnostic that never prints configured values; verify a fabricated duplicate setting and ordinary comments/whitespace.

## 2026-12-28

Default branch `main` at [`0aa270ccc8a4`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/0aa270ccc8a44f7ae01296f1ec643de4bd5e7dba); active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Read-only static source/proposal review at pinned head; cumulative SAGA_IDEAS.md checked; no execution.

1. In minni/proxy.py ProxyCore._stream, classify a producer exception outside ProxyError rather than the unconditional sentinel producing an apparently successful end; mocked iterator raises OSError after one chunk and caller receives partial-error status.
2. In minni/proxy.py ProxyCore._stream, bound the inter-thread queue and terminate upstream consumption when the emitter disconnects; use a fake fast producer and slow/cancelled emitter and assert bounded queued messages.
3. In minni/proxy.py ProxyCore._stream, distinguish a legitimate DONE marker from EOF before DONE; a synthetic SSE stream ending after one text delta must not be recorded as completed solely because the iterator stopped.
4. In minni/proxy.py ProxyCore._stream, expose malformed data-event count or typed terminal diagnostic instead of silently dropping every invalid JSON event; compare heartbeat-only vs valid and malformed event sequences.
5. In minni/proxy.py ProxyCore._collect, validate that choices is a nonempty list of mappings before selecting the first; synthetic empty array and non-object choices must surface a predictable ProxyError.

Limitations: No tests run, no edits. Limited to inspected files and no padding to ten.

## 2026-12-29

Default branch `main` at [`b25a3e9b328f`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/b25a3e9b328fb0b0c035860ac573a5f3d5dfbe3f); active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Code: minni/maintenance.py and minni/retrieval.py; cumulative ledger.

1. In minni/maintenance.py conversation_jsonl, offer an iterator of JSONL records so export can stream long histories without retaining all serialized messages; check identical bytes against the existing helper on a synthetic Unicode conversation.
2. In maintenance.py check_store, report incomplete observations separately from failed invariant checks if a store operation raises; fake one unavailable integrity query and ensure no false OK.
3. In maintenance.py check_store, capture the audit from one coherent read snapshot if the Store allows it, or explicitly flag changes during observation; test a mocked message append between conversation and summary enumeration.
4. In maintenance.py StoreCheck, expose typed problem categories alongside human-readable prose to permit a doctor CLI to group findings; check gap and out-of-conversation summary fixtures.
5. In minni/retrieval.py rrf_fuse, count only the earliest rank of an item per signal; duplicate results from a signal should not multiply its weight; test repeated item in one ranking against an independent hit.
6. In retrieval.py rrf_fuse, reject negative and noninteger smoothing values before calculating scores to avoid division or undefined ranking; test negative, Boolean and valid zero.
7. In retrieval.py cosine, scale finite high-magnitude vectors before normalization to avoid overflow corrupting rank; compare collinear vectors with ordinary and large finite components.
8. In retrieval.py split_text, validate max_chars as a positive integer; reject zero and fractional lengths before splitting and retain the exact-size boundary behavior.
9. In retrieval.py split_text, add a fixture for a long sentence ending exactly one chunk before the next small sentence, proving no empty chunk or character loss at seams.
10. In retrieval.py RetrievalResult.metadata, add per-signal candidate count and successful signal status so zero hits distinguish all-empty evidence from no available signal; test a mocked working FTS and absent vector adapter.

Limitations: Static proposal-only review; no tests run. Fewer than ten where additional distinct evidence was insufficient.


## 2026-12-30

Default branch `main` at [`c337d897513c`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/c337d897513c86d7b77abd820343367374a044e9); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Static pinned-source review of minni/retrieval.py; proxy.py; README and cumulative dated SAGA_IDEAS.md compared including December 29. No execution. Second sample: minni/maintenance.py. Compared prior ledger for these symbols.

1. **minni/retrieval.py Retriever.search** — Check embedding vector dimension equality before zip-like map multiplication; reject wrong-shaped query vector with typed degraded result.
   - Payoff: Prevent silent partial similarity scoring.
   - Check: Fake query vector shorter than stored vectors.
2. **minni/retrieval.py Retriever.search** — Treat zero-norm query vector as available-but-uninformative, distinct from endpoint failure.
   - Payoff: Improve signal diagnosis.
   - Check: Fake embedding endpoint returning zero vector.
3. **minni/retrieval.py Retriever.search** — Do not classify Tier B as successfully contributing when search threw; expose attempted/available metadata separately.
   - Payoff: Truthful retrieval signal receipt.
   - Check: Faulting adapter and working zero-result adapter.
4. **minni/retrieval.py Retriever.search** — Cap true Tier B depth even when adapter returns excess results.
   - Payoff: Bound fusion work for an ordinary adapter bug.
   - Check: Mock adapter returning depth+1 rows.
5. **minni/retrieval.py Retriever.search** — Continue fused iteration until Tier B allowance is satisfied as well as local quotas; test intentional early-stop semantics.
   - Payoff: Avoid losing lower-ranked external candidates merely because local slots filled.
   - Check: Synthetic list with Tier B key after full local quotas.
6. **minni/maintenance.py check_store** — Use generator comparison to detect first incorrect message sequence without constructing a second full range list.
   - Payoff: Reduce temporary memory on very large logs.
   - Check: Fake long ordered sequence and one gap near end.
7. **minni/maintenance.py check_store** — Add a summary endpoint cache keyed by message ID during one read snapshot.
   - Payoff: Avoid repeated lookups for shared boundaries.
   - Check: Count fake lookup calls for overlapping summaries.
8. **minni/maintenance.py conversation_jsonl** — Record an optional detached export schema manifest rather than altering raw JSONL message schema.
   - Payoff: Version the portable format without breaking legacy readers.
   - Check: Roundtrip same export bytes plus independent manifest.
9. **minni/maintenance.py StoreCheck.summary_line** — Include separate count of invariant kinds and affected rows as optional diagnostics.
   - Payoff: Compare severity of multiple gaps versus many repeats.
   - Check: Toy problems from two distinct invariants.
10. **minni/maintenance.py conversation_jsonl** — Use strict canonical finite JSON policy for metadata or emit explicit export validation error.
   - Payoff: Prevent nonportable special numeric tokens.
   - Check: Synthetic message metadata with NaN and valid finite numeric fields.

Coverage note: Ten qualifying proposals; bounded sample, no execution.



## 2026-12-31

Default branch `main` at [`6717b3251662`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/6717b3251662737ef8d6c00728dbc14c015196cb); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: bounded pinned-source sample and cumulative idea-ledger comparison. No execution.

1. **minni/maintenance.py check_store** — Report total checked sequence count alongside problem count
   - Payoff: Makes partial coverage visible
   - Check: Fixture two conversations, one empty
2. **minni/retrieval.py RetrievalResult.metadata** — Add explicit retrieval-result schema version
   - Payoff: Makes additions compatible with existing consumers
   - Check: Fixture decode old and new metadata
3. **minni/retrieval.py index_pending** — Record counts per source category rather than aggregate indexing duration alone
   - Payoff: Helps identify maintenance bottlenecks
   - Check: Fixture pending message, summary and working-state entries
4. **minni/proxy.py main** — Validate resolved port syntax and range with explicit operator-facing diagnostic before serving
   - Payoff: Improves startup errors for environment configuration
   - Check: Invalid environment port and valid explicit command-line port
5. **minni/proxy.py serve** — Expose requested versus actual bind port in startup receipt to support dynamic test port
   - Payoff: Avoids misleading address reporting
   - Check: Mock server assigned ephemeral port

Coverage note: 5 qualifying public proposals; bounded sample, no code changes or tests executed.


## 2027-01-01

Default branch `main` at [`2ec3e364e09d`](https://github.com/hrabanazviking/RuneForgeAI-Minni/tree/2ec3e364e09d038d692e24e26908eaf4f9aa0ddc); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: bounded pinned-source sample and cumulative idea-ledger comparison. No execution.

1. **minni/retrieval.py rrf_fuse** — Stable tie contract for numeric identifiers: Define a canonical type-aware tie key instead of relying on lexical string form of heterogeneous IDs.
   - Payoff: Makes rankings reproducible across native and serialized identifiers.
   - Check: Two equal score hits IDs 2 and 10 plus string identifier..
2. **minni/retrieval.py split_text** — Lineage offsets: Add span-local character offsets alongside split pieces with a backward-compatible wrapper.
   - Payoff: Enables precise source location.
   - Check: A toy paragraph with repeated sentences and multibyte characters..
3. **minni/retrieval.py cosine** — Uninformative comparison status: Introduce an optional status-returning wrapper to distinguish incompatible vector shapes and zero norm from true orthogonality.
   - Payoff: Keeps absence separate from score zero.
   - Check: One orthogonal vector, one empty vector, one mismatch..
4. **minni/retrieval.py RetrievalResult** — Canonical hit ordering serialization: Add explicit deterministic tie-order fixture for combined local and remote ranked hit descriptors.
   - Payoff: Improves repeatability of metadata consumers.
   - Check: Two signals with equal ranks and reorder their input mapping..
5. **minni/config.py Config.source_path** — Configuration origin tracing: Add optional per-setting source category (default/file/environment) to a sanitized diagnostic without printing actual values.
   - Payoff: Makes configuration overrides understandable.
   - Check: Toy file value overridden by fake environment..
6. **minni/config.py Config.tier_table** — Role-preserving profile identities: Provide optional profile fingerprint based on declared model/config revision, without endpoint or credentials in digest receipts.
   - Payoff: Allows stale capability cache detection.
   - Check: Change a model revision and leave other tier role untouched..
7. **minni/maintenance.py conversation_jsonl** — Iterator export seam: Provide separate stream writer that preserves existing JSONL ordering and exact fields without collecting all serialized lines.
   - Payoff: Bounds memory for large logs.
   - Check: Compare streamed and existing output on small fake logs..
8. **minni/maintenance.py check_store** — Read-snapshot evidence watermark: Run report in one explicitly read-only consistent snapshot or label best-effort coverage.
   - Payoff: Avoids mixed report counts while writes occur.
   - Check: Mock serial snapshots with changing message count..
9. **minni/maintenance.py StoreCheck** — Diagnostic format preview: Add machine-readable counts separated from human display line and report completeness marker.
   - Payoff: Improves caller integration.
   - Check: Compare a complete and interrupted synthetic report..
10. **minni/maintenance.py conversation_jsonl** — Exact newline/Unicode preservation fixture: Check embedded newline, combining characters and literal braces survive export parsing unchanged.
   - Payoff: Protects portability of original messages.
   - Check: Two fictional strings with multiline content..

Coverage note: 10 qualifying public proposals; bounded sample, no code changes or tests executed.
