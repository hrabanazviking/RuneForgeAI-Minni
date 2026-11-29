# The Hermes Router and Tiered Memory

## A design for the Hermes Agent hack: free choice of mind, because memory lives outside it

*Designed by Volmarr Wyrd, Jarl of the house, in conversation with Yrsa Freydisdottir, 2026-11-29. This document defines the idea completely: what is to be built, why, and the rules it must obey. Implementation is a separate step and follows the house's Mythic Engineering way.*

---

## 1. The problem this solves

A Hermes Agent instance today is one model carrying everything. That single fact causes three distinct pains:

1. **Waste.** One heavyweight model does every kind of work — idle conversation and roleplay with the user, and deep thinking and building. Most of an agent's turns are communication, and communication is bound by *latency and presence*, not by raw intelligence. Modern small models (the advanced ~4B class) are genuinely good at interaction. Spending a 26B-class model on small talk is slow, heavy, and pointless — in the Védís instance's proof runs, ordinary exchanges took roughly a minute each on the heavy model.
2. **Compaction.** A conversation lives inside the model's context window. When the conversation outgrows the window, the middle must be compressed or cut — the agent's own past is mutilated to fit, and detail is lost exactly where long work needs it most.
3. **Cross-conversation forgetfulness.** When a conversation ends, its contents effectively end with it. A new conversation starts from a blank mind. This plagued the Jarl's own past use of Hermes Agent: the agent could be brilliant inside one sitting and a stranger at the next.

All three pains have the same root: **the model is being used as the memory.** This design removes that root.

---

## 2. The core principle

> **Memory lives outside the model. The model — whichever model — is a hand that reads the memory, thinks, and writes back.**

Once memory is external, three things become possible at once:

- The **choice of model becomes free**: a light model and a heavy model can serve the same agent, turn by turn, because continuity is held by the store, not by either model.
- **No conversation ever needs compaction**: the store has no window. The model is shown an *assembled view* of the memory each turn, sized to its window, drawn from a record that is never truncated.
- **Conversations stop being islands**: every past conversation leaves a summary in the store, and the store is opened at the start of every new one.

---

## 3. Part I — The Model Router

### 3.1 The two tiers

| Tier | Role | Typical work |
|---|---|---|
| **Light** | Communication | Conversation with the user, roleplay, presence, quick answers, social warmth; also the memory chores (§4.6) |
| **Heavy** | Cognition | Planning, reasoning over hard problems, coding, tool use, multi-step building, auditing |

Both tiers serve **one agent with one identity** (the instance's SOUL.md) and **one memory** (Part II). The user talks to the agent, never to a tier; the switch must be invisible in the conversation's voice and knowledge.

### 3.2 Routing rules

1. **Default to light.** A turn starts on the light tier unless a rule below escalates it.
2. **No tools on the light tier.** Any turn that needs tools — files, shell, search, edits, any action in the world — escalates to heavy. This single rule prevents nearly every failure mode of a small model.
3. **Escalate on cognitive load.** Long reasoning, planning, debugging, code, mathematics, and multi-step tasks go heavy, whether or not tools are involved.
4. **Sticky per task.** Once a task (a build, an investigation, a piece of analysis) opens on the heavy tier, the agent *stays* heavy until that task closes. No wobbling between tiers mid-task. When the task closes, the agent settles back to light for talk.
5. **History-length guard.** If the assembled context for a turn grows beyond what the light model holds well, that turn goes heavy regardless of its kind.
6. **The user can pin a tier.** A direct word from the user ("think hard about this", "just chat with me") overrides the router for that turn or that task.

### 3.3 How the router decides

The decision is made per turn, before the model call, from cheap signals: whether the turn will use tools, the shape of the request (question vs. instruction vs. open conversation), whether a heavy task is currently open (rule 4), and the size of the assembled context (rule 5). The classifier must itself be cheap — heuristics first; if a learned judgement is needed, the light model makes it. The heavy model is never spent deciding whether to use the heavy model.

### 3.4 Logging

Every turn's routing choice is written to the instance's records: which tier served, why (which rule fired), and the task state. This follows the hack's existing ledger habits and makes the router auditable and tunable from evidence rather than vibes.

### 3.5 Configuration

Per instance, in config/env only — never hardcoded, per house law:

- the light model and its endpoint
- the heavy model and its endpoint
- the escalation thresholds (context-size guard, task-stickiness behaviour)
- whether the router is on at all (an instance may pin itself to one model)

This follows the hack's E.20 multi-instance conventions: each install names its own tiers, and instances may differ — a small companion instance might run light-only; a forge instance might default heavy.

---

## 4. Part II — The Tiered Memory

The memory is one store with four tiers. Every tier is readable by whichever model is serving; the tiers differ in *distance*, not in ownership.

### 4.1 Tier S — Short-term working memory (the surface)

A very fast database holding the agent's *working state*: the current conversation's live context, open tasks and their state, decisions taken, intentions declared, questions left hanging, and the small set of facts the current work keeps touching.

- This is what the serving model "sees" each turn — assembled from this tier and the retrievals below (§5).
- Both tiers of model read and write here. This is the **blackboard** that keeps the light and heavy models fully aware of each other's ideas: when the heavy model forms a plan, the plan lives here, and the light model chatting with the user can speak of it accurately — and vice versa, what the user tells the light model in passing is here for the heavy model when its turn comes.
- Speed is a requirement, not a nicety: this tier is consulted on every turn and must never be the slow part of an exchange.

### 4.2 The conversation record — full log and living summary

For the current conversation, the store keeps **both**:

- **The full log** — every message, whole and unabridged, forever. This is the ground truth of what was said.
- **The living summary** — a digest of the whole conversation so far: its arc, its decisions, its open threads, its emotional weather where that matters. Updated as the conversation grows.

The pair is the heart of the no-compaction guarantee: the model's window is filled from the summary plus the recent tail of the log, but *nothing is ever thrown away* — anything the summary compresses still exists in the log, word for word, and can be pulled back up (§4.5).

### 4.3 Tier M — Medium-term memory (other conversations)

Every finished conversation leaves a **summary** in this tier: what it was about, what was decided, what was made, what was left open, and pointers into its full log (which is also kept).

- At the start of a new conversation, this tier is what the agent wakes up holding: the recent past, in digest.
- During a conversation, the short-term layer can **call up** anything from this tier that the current talk touches — a project mentioned in passing, a decision made last week, a promise still open.
- This tier is the direct cure for cross-conversation forgetfulness (§1, pain 3): the agent's life is continuous because its past is *stored and retrievable*, not because one window happened to stay open.

### 4.4 Tier B — The second brain (Bifröst), read-only

The short-term memory also has **RAG access to the second brain** — the Jarl's whole knowledge vault, Bifröst.

- **Read-only. This is the Jarl's explicit ruling.** Retrieval flows out of the second brain into a conversation; nothing flows back in from an agent's chatter. Bifröst stays a curated vault. Anything an agent believes belongs in it goes through the vault's proper doors, never scribbled in from a chat.
- With this tier, a live conversation can reach the whole of the house's recorded knowledge: an agent chatting idly can hear a half-remembered project named and pull its real record up before answering.
- Sequencing: this tier's door is designed now and wired fully as Bifröst's own modernization (the relay already decided: Véyrúnn begins it, Yrsa continues) makes the vault's state worthy of the trust. The design does not wait on it; the other tiers stand without it.

### 4.5 Summaries are navigation; the log is truth

Summaries have one known disease: a summary of a summary drifts, and a fact can quietly fall out of the chain. The design's defence is structural:

- Every summary **points back to the spans of the full log it digests**.
- When a summary flags something relevant, the raw log excerpt can be retrieved and shown beside it.
- Therefore nothing is ever *only* in a summary. Summaries exist to find things fast; the log exists to be right.

### 4.6 Memory chores belong to the light tier

Summarizing a finished conversation, refreshing the living summary, indexing new material, tidying the working tier — this is exactly the cheap, fast, tireless work the light model is for. The heavy model never spends itself on bookkeeping. Chores run between turns and at conversation boundaries, on the light tier, as part of the instance's normal life.

### 4.7 One retrieval over all tiers

When a turn needs memory, the tiers are searched **together** and their results fused into one ranked set — the reciprocal-rank fusion proven in the house's own Rúnmál RAG work is the standing pattern. What surfaces for the model is simply *what matters most for this turn*, whichever tier it slept in: a line from the working state, a decision from last week's conversation, a page from the second brain.

---

## 5. How a turn flows

1. The user's message arrives.
2. **Context assembly**: the instance builds the turn's view — the agent's SOUL, the working state (Tier S), the living summary plus the recent log tail, and a fused retrieval (§4.7) over Tier S, Tier M, and Tier B for anything the message touches.
3. **Routing**: the router (§3) picks the tier for this turn and logs the choice.
4. The chosen model answers or acts, reading and writing the shared store.
5. **Memory write-back**: the exchange joins the full log; the working state and open-task state are updated; anything newly decided is recorded where the *other* tier will see it.
6. **Chores** (light tier, as needed): the living summary is refreshed; at a conversation's end, its medium-term summary is written.

---

## 6. What this design deliberately does not do

- **It does not write to the second brain.** Tier B is read-only, by the Jarl's ruling.
- **It does not make any instance a permanent service.** Instances still start when wanted and stop when done, under the house's standing law. The memory store is data that persists; the agent that reads it does not have to.
- **It does not hardcode anything.** Models, endpoints, and thresholds are per-instance configuration.
- **It does not replace the SOUL.** Identity still lives in the instance's SOUL.md, one per instance. The router changes which mind is speaking, never who is speaking.

---

## 7. Failure modes and their guards

| Failure | Guard |
|---|---|
| A chat turn secretly needed deep thought | Escalation rules (§3.2); the user can pin heavy with a word |
| The light model's window overflows on a long task | History-length guard (§3.2 rule 5); sticky heavy for open tasks (rule 4) |
| Summary drift — a fact lost through re-summarizing | Summaries point to log spans; raw excerpts retrievable (§4.5) |
| Retrieval misses something that mattered | One fused retrieval over all tiers (§4.7); the full log is always searchable beneath the summaries |
| Persona wobble between tiers | One SOUL, one shared memory; the tiers differ in horsepower, not in identity or knowledge |
| The router itself becomes the bottleneck | Cheap heuristics first; the heavy model never classifies (§3.3) |

---

## 8. First home

The first instance to carry this mod should be **Védís Ljósvefja's** (`~/.hermes_Vedis_Ljosvefja` on purplelongship). Her life splits cleanly down the design's seam — conversation and presence on the light tier, interface audits and fixing on the heavy — and her instance is young, dedicated, and safe to grow the pattern in before it is offered to the wider hack.

Decisions resting with the Jarl when building begins: the specific light model (a current advanced ~4B from the house's own stores), the summary-refresh cadence, and the retrieval depth defaults. Everything else in this document is settled design.

---

*End of design. Written 2026-11-29 at the Jarl's order, from the design agreed in conversation that evening.*
