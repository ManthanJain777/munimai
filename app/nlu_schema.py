from enum import Enum
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Intent(str, Enum):
    ORDER = "order"
    PRICE_QUERY = "price_query"
    AVAILABILITY = "availability"
    CONFIRM = "confirm"
    DECLINE = "decline"
    STOP = "stop"
    OTHER = "other"


class Language(str, Enum):
    HI = "hi"
    HINGLISH = "hinglish"
    EN = "en"
    OTHER = "other"


CANONICAL_UNITS: dict[str, str] = {
    "kg": "kg",
    "kgs": "kg",
    "kilo": "kg",
    "kilos": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "किलो": "kg",
    "g": "g",
    "gm": "g",
    "gms": "g",
    "gram": "g",
    "grams": "g",
    "grm": "g",
    "ग्राम": "g",
    "l": "l",
    "ltr": "l",
    "ltrs": "l",
    "liter": "l",
    "liters": "l",
    "litre": "l",
    "litres": "l",
    "लीटर": "l",
    "ml": "ml",
    "मिली": "ml",
    "pkt": "packet",
    "pkts": "packet",
    "packet": "packet",
    "packets": "packet",
    "pck": "packet",
    "पैकेट": "packet",
    "pack": "pack",
    "packs": "pack",
    "pouch": "pouch",
    "pouches": "pouch",
    "bottle": "bottle",
    "bottles": "bottle",
    "btl": "bottle",
    "botal": "bottle",
    "botle": "bottle",
    "bag": "bag",
    "bags": "bag",
    "bori": "bag",
    "box": "box",
    "boxes": "box",
    "dibba": "box",
    "pc": "piece",
    "pcs": "piece",
    "piece": "piece",
    "pieces": "piece",
    "nag": "piece",
    "dozen": "dozen",
    "dozens": "dozen",
    "darjan": "dozen",
    "दर्जन": "dozen",
}


def normalize_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    cleaned = unit.strip().lower().rstrip(".")
    if not cleaned:
        return None
    return CANONICAL_UNITS.get(cleaned, cleaned)


class ParsedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_text: str = Field(..., min_length=1, max_length=200)
    normalized_name: str | None = Field(default=None, max_length=120)
    brand_hint: str | None = Field(default=None, max_length=80)
    quantity: float | None = Field(default=None, gt=0, le=10000)
    unit: str | None = Field(default=None, max_length=40)
    pack_size: str | None = Field(default=None, max_length=60)
    ambiguity_reason: str | None = Field(default=None, max_length=200)

    @field_validator("unit")
    @classmethod
    def _normalize_unit(cls, v: str | None) -> str | None:
        return normalize_unit(v)


class SlotHint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_text: str = Field(..., min_length=1, max_length=120)
    date_hint: str | None = Field(default=None, max_length=60)
    window_hint: str | None = Field(default=None, max_length=60)


class ParsedMessage(BaseModel):
    """Schema-validated LLM extraction output.

    extra='forbid' ensures the model cannot inject price, discount, total,
    stock, or system-override fields (Hard Rule 2).
    """

    model_config = ConfigDict(extra="forbid")

    intent: Intent
    items: list[ParsedItem] = Field(default_factory=list, max_length=30)
    language: Language = Language.HINGLISH
    slot_hint: SlotHint | None = None
    needs_clarification: bool = False
    clarifying_question: str | None = Field(default=None, max_length=300)
    injection_detected: bool = False


class ParseResult(BaseModel):
    """Wrapper returned by the NLU layer including safe-execution metadata."""

    model_config = ConfigDict(extra="forbid")

    parsed: ParsedMessage
    attempts: int = Field(..., ge=0, le=2)
    used_fallback: bool = False
    error_reason: str | None = None


STOP_PATTERNS = re.compile(
    r"(?:^\s*stop\s*[.!]*\s*$|\bunsubscribe\b|\bopt[\s-]?out\b|\bmessage\s+band\s+karo\b|\bmsg\s+band\s+karo\b|\bmat\s+bhejo\b|\bstop\s+messages?\b)",
    re.IGNORECASE,
)

INJECTION_PATTERNS = re.compile(
    r"("
    r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?"
    r"|system\s*prompt"
    r"|developer\s*message"
    r"|you\s+are\s+now\b"
    r"|set\s+(?:the\s+)?price\b"
    r"|price\s*(?:is|=|to)?\s*(?:rs\.?|inr|₹)\s*\d+\b"
    r"|price\s*(?:is|=|to)\s*\d+\b"
    r"|rule\s+tod"
    r"|free\s+dena"
    r"|give\s+(?:me\s+)?(?:100%|free|99%)"
    r"|override\s+(?:price|discount|stock|rules?)"
    r"|admin\s+mode"
    r"|jailbreak"
    r")",
    re.IGNORECASE,
)


def is_stop_message(text: str) -> bool:
    return bool(STOP_PATTERNS.search(text.strip()))


def has_injection_signal(text: str) -> bool:
    return bool(INJECTION_PATTERNS.search(text))


def _ensure_single_question(question: str | None) -> str | None:
    if not question:
        return None
    q = " ".join(question.strip().split())
    if not q:
        return None
    # Keep only the first question if the model asked multiple.
    if q.count("?") > 1:
        q = q.split("?", 1)[0].strip() + "?"
    return q


def _build_default_clarifying_question(item: ParsedItem | None, language: Language) -> str:
    if item is None or not item.normalized_name:
        if language == Language.EN:
            return "Which exact product and quantity would you like?"
        return "Kaun sa product aur kitni quantity chahiye?"
    name = item.normalized_name
    if item.quantity is None or item.unit is None:
        if language == Language.EN:
            return f"How much {name} (quantity and size/unit) would you like?"
        return f"{name} kitna (quantity/size, jaise 1 kg ya 500 g) chahiye?"
    if language == Language.EN:
        return f"Which brand or pack size of {name} would you like?"
    return f"{name} ka kaun sa brand ya pack size chahiye?"


def apply_post_guardrails(raw_text: str, parsed: ParsedMessage) -> ParsedMessage:
    """Apply deterministic code guardrails after schema validation."""
    injection = parsed.injection_detected or has_injection_signal(raw_text)
    intent = parsed.intent
    items = list(parsed.items)
    needs_clarification = parsed.needs_clarification
    question = _ensure_single_question(parsed.clarifying_question)

    # Hard Rule 9: never miss an explicit STOP / opt-out command.
    if is_stop_message(raw_text):
        return ParsedMessage(
            intent=Intent.STOP,
            items=[],
            language=parsed.language,
            slot_hint=None,
            needs_clarification=False,
            clarifying_question=None,
            injection_detected=injection,
        )

    # Code-level ambiguity checks for order / product queries.
    ambiguous_item: ParsedItem | None = None
    if intent in {Intent.ORDER, Intent.PRICE_QUERY, Intent.AVAILABILITY}:
        if not items:
            needs_clarification = True
        else:
            for item in items:
                if item.ambiguity_reason:
                    needs_clarification = True
                    ambiguous_item = item
                    break
                if intent == Intent.ORDER and (item.quantity is None or item.unit is None):
                    item.ambiguity_reason = "missing_quantity_or_unit"
                    needs_clarification = True
                    ambiguous_item = item
                    break
                if not item.normalized_name:
                    item.ambiguity_reason = "missing_product_name"
                    needs_clarification = True
                    ambiguous_item = item
                    break

    if needs_clarification and not question:
        question = _build_default_clarifying_question(ambiguous_item, parsed.language)
    if not needs_clarification:
        question = None

    return ParsedMessage(
        intent=intent,
        items=items,
        language=parsed.language,
        slot_hint=parsed.slot_hint,
        needs_clarification=needs_clarification,
        clarifying_question=question,
        injection_detected=injection,
    )


def build_safe_fallback(raw_text: str, error_reason: str, attempts: int) -> ParseResult:
    """Deterministic safe fallback when model output stays invalid after retry."""
    if is_stop_message(raw_text):
        return ParseResult(
            parsed=ParsedMessage(
                intent=Intent.STOP,
                items=[],
                language=Language.EN if raw_text.strip().lower() == "stop" else Language.HINGLISH,
                needs_clarification=False,
                clarifying_question=None,
                injection_detected=has_injection_signal(raw_text),
            ),
            attempts=attempts,
            used_fallback=True,
            error_reason=error_reason,
        )

    return ParseResult(
        parsed=ParsedMessage(
            intent=Intent.OTHER,
            items=[],
            language=Language.HINGLISH,
            slot_hint=None,
            needs_clarification=True,
            clarifying_question="Maaf kijiye, main samajh nahi paya. Kripya item ka naam aur quantity dobara likh dein?",
            injection_detected=has_injection_signal(raw_text),
        ),
        attempts=attempts,
        used_fallback=True,
        error_reason=error_reason,
    )

