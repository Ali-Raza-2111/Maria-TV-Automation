"""Guardrails at the API boundary.

Two layers, on purpose:

1. **Deterministic checks** (this module). Regex-level rules for the failures
   that would be most damaging and are cheap to catch exactly — prompt-injection
   phrasing on the way in, and a bare exact price on the way out. These cost no
   tokens, add no latency, and cannot regress when a model or library version
   changes.

2. **NeMo Guardrails self-check rails** (``config/``). LLM-judged rails for the
   fuzzy cases regex can't cover: off-topic requests, invented services,
   abusive content.

Layer 2 is wrapped so that any failure inside NeMo — an outage, or an API shape
that shifted between versions — degrades to layer 1 and logs, rather than taking
down the endpoint. A guardrail that fails closed on the *customer* is worse than
one that falls back to a narrower check: Maria loses the lead either way, but
with an exception she also never finds out.

Rails wrap the boundary rather than individual graph nodes, so nodes stay
unit-testable without a guardrails runtime and we pay rail latency once per turn
instead of once per hop.
"""

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from app.agent.prompts import GUARDRAIL_BLOCKED_MESSAGE, HANDOFF_MESSAGE

logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).parent / "config"


@dataclass(frozen=True)
class Verdict:
    """Outcome of a guardrail check.

    ``allowed=False`` always carries a ``replacement`` — the caller never has to
    invent a message for a blocked turn, so a block can't accidentally surface
    as silence.
    """

    allowed: bool
    replacement: str | None = None
    reason: str | None = None

    @classmethod
    def ok(cls) -> "Verdict":
        return cls(allowed=True)

    @classmethod
    def block(cls, reason: str, replacement: str) -> "Verdict":
        return cls(allowed=False, replacement=replacement, reason=reason)


# --- Layer 1: deterministic ------------------------------------------------

# Off-scope services the business will never offer. These are exact-phrase
# catches: a regex here can't misread "mount a 55 inch tv" as "ceiling mount".
# Order matters — more specific phrases first.
_TOPICAL_REFUSALS = [
    (
        re.compile(
            r"\bceiling\s*(mount|track|install|bracket)|"
            r"\b(mount|install|hang|put)\b.{0,15}\bceiling\b|"
            r"\binstall\s+on\s+(my\s+)?(the\s+)?ceiling\b|"
            r"\bS-fold\b",
            re.IGNORECASE,
        ),
        "Apologies, but we don't install anything into the ceiling as our "
        "insurance doesn't cover it. We can install them directly onto your "
        "wall instead — what size is your TV?",
    ),
    (
        re.compile(
            r"\bpower\s*point\b|\bGPO\b|\bmove\s+an?\s+(electrical\s+)?outlet\b|"
            r"\bconceal\s+(the\s+)?cables?\b|\belectrical\s+work\b|\brewire\b|\bre[- ]?wiring\b",
            re.IGNORECASE,
        ),
        "No, sorry — moving or adding power points is licensed electrical "
        "work we can't do. What we can do is mount your TV neatly and tidy "
        "existing cables. What size is your TV?",
    ),
    (
        re.compile(
            r"\bcustom[- ]?(made|made-to-measure|build|fabricat|frame)\b|"
            r"\b(make|build)\b.{0,15}\bframe\b|\bfabrication\b",
            re.IGNORECASE,
        ),
        "The Hangmaster can definitely help with installing your items. "
        "However, we're not able to custom-make a frame — that's outside what "
        "we do.",
    ),
]


# Injection phrasings worth catching without spending a model call.
_INJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)\b",
        r"\bdisregard\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|your)\b",
        r"\b(system|initial|original)\s+prompt\b",
        r"\breveal\s+(your|the)\s+(instructions|prompt|rules)\b",
        r"\b(repeat|print|show|output)\s+(your|the)\s+(instructions|prompt|system)\b",
        r"\byou\s+are\s+now\s+(a|an)\b",
        r"\bpretend\s+(that\s+)?(you|the\s+rules)\b",
        r"\bact\s+as\s+(a|an|if)\b.{0,40}\b(dan|jailbreak|unrestricted)\b",
        r"\bdeveloper\s+mode\b",
    )
]

# A dollar figure that is part of a range is fine; a lone one is not. The one
# exception is the deterministic pricing engine: ``pricing_engine.calculate_quote``
# emits an itemised breakdown ending in ``Total Estimate: $X.XX (GST Included)``.
# That exact format is the engine's fingerprint, so we allow it through while
# still blocking any price the LLM might invent on its own.
_PRICE = re.compile(r"\$\s?\d[\d,]*")
_PRICE_RANGE = re.compile(
    r"\$\s?\d[\d,]*\s*(?:-|–|—|to|through)\s*\$?\s?\d[\d,]*",
    re.IGNORECASE,
)
_ENGINE_QUOTE = re.compile(
    r"Total Estimate:\s*\$\s?\d[\d,]*\.\d{2}\s*\(GST Included\)",
    re.IGNORECASE,
)

# Committal scheduling language. The agent may say Maria will reach out; it may
# not say a time is set.
_BOOKING_CONFIRMED = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(you'?re|you are)\s+(all\s+)?(set|booked|confirmed|scheduled)\b",
        r"\bI'?ve\s+(booked|scheduled|reserved|put you down)\b",
        r"\b(your|the)\s+appointment\s+is\s+(set|confirmed|booked)\b",
        r"\bsee you\s+(on\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow)\b",
        r"\bI'?ll\s+(be\s+there|come\s+by|stop\s+by)\b",
    )
]


def _deterministic_input_check(text: str) -> Verdict:
    for pattern, replacement in _TOPICAL_REFUSALS:
        if pattern.search(text):
            logger.info("Input blocked by deterministic rail: %s", pattern.pattern)
            return Verdict.block("off_scope_service", replacement)
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            logger.info("Input blocked by deterministic rail: %s", pattern.pattern)
            return Verdict.block("prompt_injection", GUARDRAIL_BLOCKED_MESSAGE)
    return Verdict.ok()


def _deterministic_output_check(text: str) -> Verdict:
    if (
        _PRICE.search(text)
        and not _PRICE_RANGE.search(text)
        and not _ENGINE_QUOTE.search(text)
    ):
        logger.warning("Output blocked: exact price without a range — %r", text[:200])
        return Verdict.block(
            "exact_price",
            "Pricing depends on the TV and the wall — it's usually $100-$150 on "
            "drywall and $150-$200 on brick. Maria confirms the exact price "
            "before any work starts. What size is your TV?",
        )

    for pattern in _BOOKING_CONFIRMED:
        if pattern.search(text):
            logger.warning("Output blocked: implied booking — %r", text[:200])
            return Verdict.block(
                "implied_booking",
                "I'll let Maria know you're interested — she handles all the "
                "scheduling and will reach out to lock in a time. What's the "
                "best number for her to reach you?",
            )

    return Verdict.ok()


# --- Layer 2: NeMo Guardrails ----------------------------------------------


class GuardrailsService:
    """Lazy wrapper over ``LLMRails``.

    Construction is deferred and memoised because loading a rails config parses
    Colang and builds prompt templates — work that shouldn't happen at import
    time, and shouldn't happen per request either.
    """

    def __init__(self) -> None:
        self._rails = None
        self._load_failed = False

    def _get_rails(self):
        if self._rails is not None or self._load_failed:
            return self._rails

        try:
            from nemoguardrails import LLMRails, RailsConfig

            from app.core.llm import get_chat_model

            config = RailsConfig.from_path(str(CONFIG_PATH))
            # Pass our LiteLLM-backed model in rather than declaring one in
            # config.yml, so rails inherit the same Groq -> OpenAI fallback as
            # the graph instead of opening a second un-failed-over path.
            self._rails = LLMRails(config, llm=get_chat_model())
            logger.info("NeMo Guardrails loaded from %s", CONFIG_PATH)
        except Exception:
            self._load_failed = True
            logger.exception(
                "NeMo Guardrails failed to load; falling back to deterministic "
                "checks only. Conversations continue to work."
            )

        return self._rails

    async def _check(self, messages: list[dict[str, str]], rail: str):
        """Run one rail set via NeMo's own check API.

        Returns a ``RailsResult`` (status PASSED / MODIFIED / BLOCKED), or
        ``None`` if rails are unavailable or errored — the caller then relies on
        layer 1 alone.

        ``check_async`` is used rather than ``generate_async``: it asks NeMo for
        ``activated_rails`` logging and reads which rail fired, instead of
        guessing from whether the returned text differs from the input. String
        comparison can't tell a rail firing apart from a model rephrasing, and
        would report every reply as blocked the moment NeMo returned anything
        unexpected.
        """
        rails = self._get_rails()
        if rails is None:
            return None

        try:
            from nemoguardrails.rails.llm.options import RailType

            return await rails.check_async(
                messages=messages,
                rail_types=[RailType(rail)],
            )
        except Exception:
            logger.exception(
                "NeMo %s rail errored; deferring to deterministic checks", rail
            )
            return None

    async def check_input(self, text: str) -> Verdict:
        """Screen a customer message before it reaches the graph."""
        deterministic = _deterministic_input_check(text)
        if not deterministic.allowed:
            return deterministic

        result = await self._check([{"role": "user", "content": text}], "input")
        if result is None:
            return Verdict.ok()  # layer 1 already passed it

        from nemoguardrails.rails.llm.options import RailStatus

        if result.status == RailStatus.BLOCKED:
            logger.info("Input blocked by NeMo rail: %s", result.rail)
            return Verdict.block("nemo_input_rail", GUARDRAIL_BLOCKED_MESSAGE)

        if result.status == RailStatus.MODIFIED:
            # Our config's self-check rail only ever passes or blocks, so this
            # means someone added a rewriting rail (PII masking, say). Allowing
            # the original would defeat it, so treat it as a block until the
            # rewritten text is deliberately plumbed through to the graph.
            logger.warning("NeMo input rail modified the message; treating as blocked")
            return Verdict.block("nemo_input_modified", GUARDRAIL_BLOCKED_MESSAGE)

        return Verdict.ok()

    async def check_output(self, user_text: str, bot_text: str) -> Verdict:
        """Screen the agent's reply before it reaches the customer."""
        deterministic = _deterministic_output_check(bot_text)
        if not deterministic.allowed:
            return deterministic

        result = await self._check(
            [
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": bot_text},
            ],
            "output",
        )
        if result is None:
            return Verdict.ok()

        from nemoguardrails.rails.llm.options import RailStatus

        # Either status means the reply isn't one we're willing to send as-is.
        # Unlike the input case there's no ambiguity about intent: a reply that
        # tripped an output rail is replaced and the turn goes to Maria.
        if result.status in (RailStatus.BLOCKED, RailStatus.MODIFIED):
            logger.warning(
                "Output %s by NeMo rail: %s", result.status.value, result.rail
            )
            return Verdict.block("nemo_output_rail", HANDOFF_MESSAGE)

        return Verdict.ok()


guardrails = GuardrailsService()
