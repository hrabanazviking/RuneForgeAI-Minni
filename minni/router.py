"""The per-turn router: which tier serves a turn, and why (M-04).

Implements charter section 3.2 in strict precedence order:

1. ``user_pin``      — a host-supplied pin flag, or a recognised pin
                       phrase in the message, wins over everything.
2. ``tools``         — a host-declared tool-bearing turn goes heavy;
                       the light tier never sees a tool. No exceptions.
3. ``sticky_task``   — an open heavy task in this conversation keeps
                       the turn heavy until the task closes.
4. ``history_guard`` — an assembled view over the light tier's
                       configured context budget goes heavy.
5. ``cognitive_load``— cheap heuristics over the request's shape
                       (see :func:`cognitive_load_score`) scoring
                       above the grey zone's high bound go heavy;
                       below the low bound the turn falls through to
                       the default.
6. ``classifier``    — inside the grey zone, the LIGHT model
                       classifies with a strict tiny verdict prompt
                       (config-gated). The heavy model is never spent
                       deciding. A failed or unparseable verdict
                       falls back to the configured grey-zone
                       default and the reason says so.
7. ``default``       — light.

With the classifier disabled, a grey-zone score resolves to
``router.grey_zone_default`` under rule ``grey_zone_default`` and the
reason says the classifier is disabled.

Every decision writes exactly one ``routing_log`` row (tier, rule
fired, reason, assembled-token estimate, task state in the reason).
The router is pure decision + logging: it never calls the serving
model itself. The only model it may call is the light-tier
classifier, through the same client surface the chores use.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional, Protocol, Sequence

from minni.assembly import estimate_tokens
from minni.client import ChatMessage, ClientError, OpenAIClient
from minni.config import Config
from minni.store import Store

logger = logging.getLogger("minni.router")

TIER_LIGHT = "light"
TIER_HEAVY = "heavy"
TIERS = (TIER_LIGHT, TIER_HEAVY)

RULE_USER_PIN = "user_pin"
RULE_TOOLS = "tools"
RULE_STICKY = "sticky_task"
RULE_HISTORY = "history_guard"
RULE_COGNITIVE = "cognitive_load"
RULE_CLASSIFIER = "classifier"
RULE_GREY_DEFAULT = "grey_zone_default"
RULE_DEFAULT = "default"


class RouterError(Exception):
    """Raised on router misuse (e.g. an unknown pinned tier)."""


@dataclass(frozen=True)
class RoutingDecision:
    """One routing decision, as written to the routing log."""

    tier: str
    rule_fired: str
    reason: str
    assembled_tokens: int = 0
    task_id: Optional[int] = None
    score: float = 0.0
    classifier_latency_ms: Optional[float] = None


# -- pin phrases --------------------------------------------------------
# A recognised pin phrase pins the tier for this turn. The set is
# deliberately small and explicit: a pin is the user's word, and it
# must be unmistakable.
PIN_PHRASES: tuple[tuple[str, str], ...] = (
    ("pin: heavy", TIER_HEAVY),
    ("use the heavy model", TIER_HEAVY),
    ("use heavy", TIER_HEAVY),
    ("heavy model", TIER_HEAVY),
    ("use the big model", TIER_HEAVY),
    ("think hard", TIER_HEAVY),
    ("pin: light", TIER_LIGHT),
    ("use the light model", TIER_LIGHT),
    ("use light", TIER_LIGHT),
    ("light model", TIER_LIGHT),
    ("use the small model", TIER_LIGHT),
    ("keep it light", TIER_LIGHT),
)


def recognised_pin(message: str) -> Optional[str]:
    """Return the tier a recognised pin phrase pins, else None."""
    lowered = message.lower()
    for phrase, tier in PIN_PHRASES:
        if phrase in lowered:
            return tier
    return None


# -- cognitive-load heuristics -------------------------------------------
# The documented signal set (charter section 3.2 rule 5). Each signal
# contributes a fixed weight; the score is capped at 1.0. Signals are
# returned by name so every decision can say exactly what fired.
_CODE_FENCE_RE = re.compile(r"```")
_STACK_TRACE_RE = re.compile(
    r"(Traceback \(most recent call last\)|File \".*\", line \d+|"
    r"\b\w*(Error|Exception)\s*:)")
_BUILD_ASK_RE = re.compile(
    r"\b(write|implement|build|create|code|develop|program)\b"
    r"[^.?!]{0,60}\b(function|script|program|app|application|module|"
    r"class|api|endpoint|service|tool|parser|engine|algorithm)\b",
    re.IGNORECASE)
_DEBUG_ASK_RE = re.compile(
    r"\b(debug|debugging|fix the bug|fix this bug|stack trace|"
    r"traceback|crash|regression)\b", re.IGNORECASE)
_PLAN_ASK_RE = re.compile(
    r"\b(plan|planning|design|architect|architecture|roadmap|"
    r"strategy|restructure|migrate)\b", re.IGNORECASE)
_ANALYSIS_ASK_RE = re.compile(
    r"\b(explain|compare|analyse|analyze|evaluate|assess|"
    r"trade-?offs?|pros and cons|why does|how does)\b",
    re.IGNORECASE)
_STEP_LINE_RE = re.compile(r"^\s*(\d+[.)]|[-*]\s|step\s+\d+)",
                           re.IGNORECASE | re.MULTILINE)

_SIGNAL_WEIGHTS = (
    ("code_fence", 0.50),
    ("stack_trace", 0.50),
    ("build_ask", 0.70),
    ("debug_ask", 0.60),
    ("plan_ask", 0.55),
    ("analysis_ask", 0.40),
    ("multi_step", 0.30),
    ("long_message", 0.25),
    ("medium_message", 0.15),
    ("multiple_questions", 0.15),
)


def cognitive_load_score(message: str) -> tuple[float, list[str]]:
    """Score a message's cognitive load in [0.0, 1.0].

    Returns the score and the names of the signals that fired, in
    the documented signal-set order.
    """
    fired: set[str] = set()
    if _CODE_FENCE_RE.search(message):
        fired.add("code_fence")
    if _STACK_TRACE_RE.search(message):
        fired.add("stack_trace")
    if _BUILD_ASK_RE.search(message):
        fired.add("build_ask")
    if _DEBUG_ASK_RE.search(message):
        fired.add("debug_ask")
    if _PLAN_ASK_RE.search(message):
        fired.add("plan_ask")
    if _ANALYSIS_ASK_RE.search(message):
        fired.add("analysis_ask")
    if len(_STEP_LINE_RE.findall(message)) >= 3:
        fired.add("multi_step")
    tokens = estimate_tokens(message)
    if tokens > 120:
        fired.add("long_message")
    elif tokens > 40:
        fired.add("medium_message")
    if message.count("?") >= 2:
        fired.add("multiple_questions")
    score = 0.0
    names: list[str] = []
    for name, weight in _SIGNAL_WEIGHTS:
        if name in fired:
            score += weight
            names.append(name)
    return min(1.0, score), names


# -- the grey-zone classifier --------------------------------------------
CLASSIFIER_SYSTEM_PROMPT = (
    "You are a routing classifier. Decide whether the user's message "
    "needs a heavy reasoning model (code, debugging, planning, "
    "multi-step building work) or a light conversational model "
    "(chat, simple questions, simple recall). Reply with exactly "
    "one word: HEAVY or LIGHT. No punctuation, no explanation."
)


def build_classifier_prompt(message: str) -> str:
    """The strict tiny verdict prompt: the message, capped, framed."""
    return ("Classify this message. Reply HEAVY or LIGHT only.\n\n"
            + message[:2000])


class ChatClient(Protocol):
    """The chat surface the classifier needs (OpenAIClient fits)."""

    def chat(self, messages: Sequence[ChatMessage],
             temperature: Optional[float] = None) -> str:
        ...


@dataclass
class Router:
    """Routes turns for one store against one instance config."""

    store: Store
    config: Config
    classifier_client: Optional[ChatClient] = None

    def __post_init__(self) -> None:
        if self.classifier_client is None and \
                self.config.router.classifier_enabled:
            self.classifier_client = OpenAIClient(
                self.config.light.endpoint, self.config.light.model)

    # -- internals ----------------------------------------------------

    def _open_heavy_task(self, conversation_id: int):
        tasks = self.store.list_tasks(scope_id=str(conversation_id),
                                      state="open")
        for task in tasks:
            if task.tier == TIER_HEAVY:
                return task
        return None

    def _task_state(self, conversation_id: int) -> str:
        tasks = self.store.list_tasks(scope_id=str(conversation_id),
                                      state="open")
        if not tasks:
            return "no open tasks"
        return "open tasks: " + ", ".join(
            f"#{t.id} tier={t.tier or 'unstamped'}" for t in tasks)

    def _decide(self, conversation_id: int, turn_seq: int, tier: str,
                rule: str, reason: str, assembled_tokens: int,
                task_id: Optional[int] = None, score: float = 0.0,
                latency: Optional[float] = None) -> RoutingDecision:
        full_reason = f"{reason} [{self._task_state(conversation_id)}]"
        self.store.log_routing(conversation_id, turn_seq, tier, rule,
                               full_reason, assembled_tokens)
        return RoutingDecision(tier=tier, rule_fired=rule,
                               reason=full_reason,
                               assembled_tokens=assembled_tokens,
                               task_id=task_id, score=score,
                               classifier_latency_ms=latency)

    def _classify(self, message: str) -> tuple[Optional[str], float, str]:
        """Ask the light model; (tier|None, latency_ms, note)."""
        assert self.classifier_client is not None
        started = time.perf_counter()
        try:
            verdict = self.classifier_client.chat(
                [ChatMessage("system", CLASSIFIER_SYSTEM_PROMPT),
                 ChatMessage("user", build_classifier_prompt(message))],
                temperature=0.0)
        except ClientError as exc:
            latency = (time.perf_counter() - started) * 1000.0
            return None, latency, f"classifier call failed: {exc}"
        latency = (time.perf_counter() - started) * 1000.0
        word = verdict.strip().upper().strip(".!")
        if word.startswith(TIER_HEAVY.upper()):
            return TIER_HEAVY, latency, "classifier verdict HEAVY"
        if word.startswith(TIER_LIGHT.upper()):
            return TIER_LIGHT, latency, "classifier verdict LIGHT"
        return None, latency, f"classifier verdict unparseable: {verdict!r}"

    # -- the decision ---------------------------------------------------

    def route(self, conversation_id: int, message: str, *,
              turn_seq: Optional[int] = None,
              assembled_tokens: int = 0,
              assembled_text: Optional[str] = None,
              pinned_tier: Optional[str] = None,
              tool_turn: bool = False) -> RoutingDecision:
        """Decide the tier for one turn and log the decision.

        ``assembled_tokens`` is the host/assembly estimate for the
        view this turn would be served with; ``assembled_text`` may
        be passed instead and is estimated with the chars/4
        heuristic. Rules fire in charter precedence order.
        """
        if pinned_tier is not None and pinned_tier not in TIERS:
            raise RouterError(
                f"pinned tier must be one of {TIERS}, got {pinned_tier!r}")
        if assembled_text is not None:
            assembled_tokens = estimate_tokens(assembled_text)
        if turn_seq is None:
            turn_seq = self.store.message_count(conversation_id) + 1
        cfg = self.config.router

        # 1. User pin wins over everything.
        pin = pinned_tier or recognised_pin(message)
        if pin is not None:
            source = "host flag" if pinned_tier else "pin phrase"
            return self._decide(
                conversation_id, turn_seq, pin, RULE_USER_PIN,
                f"user pin via {source} pins tier={pin}",
                assembled_tokens)

        # 2. Tool-bearing turns go heavy; light never sees a tool.
        if tool_turn:
            return self._decide(
                conversation_id, turn_seq, TIER_HEAVY, RULE_TOOLS,
                "host declared this a tool-bearing turn; tool turns "
                "go heavy", assembled_tokens)

        # 3. Sticky: an open heavy task holds the turn heavy.
        task = self._open_heavy_task(conversation_id)
        if task is not None:
            return self._decide(
                conversation_id, turn_seq, TIER_HEAVY, RULE_STICKY,
                f"heavy task #{task.id} ({task.title!r}) is open in "
                f"this conversation; turn stays heavy until it closes",
                assembled_tokens, task_id=task.id)

        # 4. History-length guard.
        if assembled_tokens > cfg.light_context_budget_tokens:
            return self._decide(
                conversation_id, turn_seq, TIER_HEAVY, RULE_HISTORY,
                f"assembled view estimate {assembled_tokens} tokens "
                f"exceeds the light context budget "
                f"{cfg.light_context_budget_tokens}",
                assembled_tokens)

        # 5. Cognitive load.
        score, signals = cognitive_load_score(message)
        signal_text = ", ".join(signals) if signals else "none"
        if score > cfg.grey_zone_high:
            return self._decide(
                conversation_id, turn_seq, TIER_HEAVY, RULE_COGNITIVE,
                f"cognitive-load score {score:.2f} above grey-zone "
                f"high {cfg.grey_zone_high}; signals: {signal_text}",
                assembled_tokens, score=score)
        if score < cfg.grey_zone_low:
            return self._decide(
                conversation_id, turn_seq, TIER_LIGHT, RULE_DEFAULT,
                f"cognitive-load score {score:.2f} below grey-zone "
                f"low {cfg.grey_zone_low}; signals: {signal_text}; "
                f"default tier is light", assembled_tokens,
                score=score)

        # 6. Ambiguous band: the light model classifies, or the
        #    configured default resolves it and says so.
        if not cfg.classifier_enabled or self.classifier_client is None:
            return self._decide(
                conversation_id, turn_seq, cfg.grey_zone_default,
                RULE_GREY_DEFAULT,
                f"cognitive-load score {score:.2f} in grey zone "
                f"{cfg.grey_zone_low}..{cfg.grey_zone_high}; signals: "
                f"{signal_text}; classifier disabled, resolved to "
                f"configured grey-zone default "
                f"{cfg.grey_zone_default!r}",
                assembled_tokens, score=score)
        tier, latency, note = self._classify(message)
        if tier is None:
            return self._decide(
                conversation_id, turn_seq, cfg.grey_zone_default,
                RULE_CLASSIFIER,
                f"cognitive-load score {score:.2f} in grey zone; "
                f"{note}; resolved to configured grey-zone default "
                f"{cfg.grey_zone_default!r}",
                assembled_tokens, score=score, latency=latency)
        return self._decide(
            conversation_id, turn_seq, tier, RULE_CLASSIFIER,
            f"cognitive-load score {score:.2f} in grey zone "
            f"{cfg.grey_zone_low}..{cfg.grey_zone_high}; signals: "
            f"{signal_text}; {note} in {latency:.1f} ms",
            assembled_tokens, score=score, latency=latency)
