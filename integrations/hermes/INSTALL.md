# Hermes integration (M-08) — install notes

Minni's first consumer is Vedis Ljosvefja's Hermes instance
(`HERMES_HOME=~/.hermes_Vedis_Ljosvefja`, shim `hermes-vedis`).
This directory is the source of truth for the integration; the
installed copies live in her instance root under `minni/`.

## The road taken, and why (the M-08 ladder)

1. **Plugin (road 1) — insufficient for routing.** The guides in
   her checkout (`website/docs/developer-guide/`) show three
   extension surfaces: the MemoryProvider ABC (`prefetch`,
   `queue_prefetch`, `sync_turn`, `on_session_end`, `post_setup`
   via `hermes memory setup`) covers recall and write-back only;
   a model-provider plugin registers a provider profile (an
   endpoint), it does not choose per turn; a context engine
   shapes/compacts context, it does not choose the model either.
   No plugin surface can select which provider/model serves an
   individual turn, and per-turn routing is Minni's heart.
   In-tree `plugins/memory/` is also closed to new providers by
   policy. So road 1 cannot carry the slice.
2. **Minni proxy (road 2) — taken.** `minni/proxy.py` is an
   OpenAI-compatible proxy. Her instance points at it as its
   single `custom` provider; the proxy assembles each turn's
   context through the host API, routes it (routing log in the
   store), serves it from the light or heavy backend, writes the
   exchange back (chores + indexing), injects the wake-up digest
   on a conversation's first turn, and writes the final Tier M
   summary when a conversation closes (a new session's arrival,
   or `POST /minni/close`). Tool definitions are forwarded only
   on heavy turns — the light tier never sees tools. Requests
   that are not main conversational turns (Hermes auxiliary
   calls) pass through untouched to the heavy backend and are
   never recorded. Road 3 (a patch to her checkout) was not
   needed; her Hermes tree is unmodified.

## Files

- `minni.toml.vedis` — her Minni config (tiers, store inside her
  instance root, router sized to her real identity prompt, Tier B
  door open via the M-06 env-file road). Installed as
  `~/.hermes_Vedis_Ljosvefja/minni/minni.toml`; her store is
  `minni/minni.db` beside it.
- `minni-proxy-run.sh` — starts the proxy as a plain process
  (loopback :8644, instance name `vedis-ljosvefja`). No service,
  no unit; it runs only while she is being served.
- `minni-flip.sh` — `on|off|status`: rewrites the one active
  `model.base_url` line in her `config.yaml` between the Minni
  proxy and her direct Gufo endpoint. `off` restores the exact
  pre-Minni value, so with Minni disabled her behaviour is
  byte-identical to before the integration.

## Serving window (in order)

0. Light-tier context variant (once, in the user store): the
   base `gemma4-e4b-heretic` registration bakes `num_ctx 16384`,
   too small for her identity view, so register the same-weights
   variant: a Modelfile with `FROM gemma4-e4b-heretic` and
   `PARAMETER num_ctx 65536`, then
   `OLLAMA_HOST=127.0.0.1:11435 ollama create gemma4-e4b-heretic-64k -f <Modelfile>`
   (her `minni.toml` names the variant and explains why).
1. User Ollama serve (light tier), plain process:
   `OLLAMA_MODELS=/home/volmarr/.ollama/models OLLAMA_HOST=127.0.0.1:11435 OLLAMA_CONTEXT_LENGTH=65536 ollama serve`
   (detached; stop with `pkill -f 'ollama serv[e]'` — bracket
   pattern so the kill never matches its own command line — and
   verify :11435 is closed and the system :11434 still answers).
2. `minni-proxy-run.sh` (plain process, own terminal/log).
3. `minni-flip.sh on`.
4. Serve her: `HERMES_HOME=~/.hermes_Vedis_Ljosvefja hermes-vedis chat ...`
5. Close the window in reverse: her instance stops,
   `minni-flip.sh off`, proxy stopped, Ollama serve stopped.

## Safety rails

- Her `SOUL.md` is never touched (identity is passthrough only).
- Before the first flip, `config.yaml` is copied to
  `config.yaml.pre-minni.bak` inside her instance root.
- The proxy never modifies Hermes core files; her checkout is
  untouched. With the flip off and the proxy stopped, nothing
  about her instance differs from before M-08 except added data
  files under `minni/` (and the config backup).
