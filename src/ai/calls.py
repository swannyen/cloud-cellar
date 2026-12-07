"""The two AI calls: the small item match (PLAN.md §5.3) and the free-text fallback (§5.4).

The answers are cleaned here (normalise_*). The free-text events are not to be
recorded as they come: ai.grounding keeps only what is written in the message.
"""

import re
from dataclasses import dataclass, field

from ai import claude_api, prompts
from common.actions import Action
from common.limits import MAX_DESCRIPTION_LENGTH, MAX_NAME_LENGTH
from common.numeric import is_positive
from parsing import currency, matcher

ITEM_MATCH_MAX_TOKENS = 100

# A free-text line is only sent to Claude if it has a number, a price, a tracked
# item's name or one of these, so ordinary chat costs nothing.
LOG_WORDS = (
    "bought",
    "finished",
    "finish",
    "used up",
    "ran out",
    "run out",
    "running out",
    "running low",
    "no more",
    "habis",
    "restocked",
)
_LOG_SIGNS = re.compile(r"[\d$]|\b(?:" + "|".join(LOG_WORDS) + r")\b", re.IGNORECASE)


# --- Item match -----------------------------------------------------------------


@dataclass
class ItemMatch:
    """The item match's answer, cleaned (see normalise_item_match)."""

    item_id: str | None  # a tracked item's ID, or None when the phrase is something new
    name: str  # the name for a new item; "" when the phrase isn't a household product
    base_unit: str
    usage: dict = field(default_factory=dict)


def match_item(phrase, items) -> ItemMatch:
    """Ask Claude which tracked item a phrase means. Raises claude_api.ClaudeError on failure."""
    data, message = claude_api.complete_json(
        prompts.ITEM_MATCH_PROMPT,
        item_match_content(phrase, items),
        prompts.ITEM_MATCH_SCHEMA,
        max_tokens=ITEM_MATCH_MAX_TOKENS,
    )
    match = normalise_item_match(data, {item["item_id"] for item in items})
    match.usage = message.get("usage") or {}
    return match


def item_match_content(phrase, items) -> str:
    """The per-phrase prompt: just IDs and names, to keep the call small."""
    lines = ["Items (id | name):"]
    lines += [f"{item['item_id']} | {item['name']}" for item in items] or ["(none yet)"]
    lines += ["", f"Phrase: {phrase}"]
    return "\n".join(lines)


def normalise_item_match(data, known_ids) -> ItemMatch:
    """Clean the model's answer. An ID that isn't a tracked item counts as a new item."""
    data = data if isinstance(data, dict) else {}
    # Structured outputs don't guarantee enum capitalisation.
    item_id = (_text(data.get("item_id")) or "").lower()
    base_unit = (_text(data.get("base_unit")) or "").lower()
    return ItemMatch(
        item_id=item_id if item_id in known_ids else None,
        name=(_text(data.get("new_item_name")) or "")[:MAX_NAME_LENGTH].strip(),
        base_unit=base_unit if base_unit in prompts.BASE_UNITS else "piece",
    )


# --- Free-text fallback -------------------------------------------------------------


@dataclass
class FreeTextEvent:  # pylint: disable=too-many-instance-attributes  # one field per schema field
    """One event the model read from free text, cleaned (see normalise_free_text).

    Fields are as in prompts.FREE_TEXT_SCHEMA, except adds (adds_to_count).
    """

    action: Action | str
    item_name: str
    item_id: str | None = None
    base_unit: str = "piece"
    quantity_text: str | None = None
    total_price: float | None = None
    currency: str | None = None
    total_price_home: float | None = None
    store: str | None = None
    brand: str | None = None
    adds: bool = False  # a count that adds to an earlier one
    expiry_text: str | None = None
    description: str | None = None


@dataclass
class Parsed:
    """The free-text fallback's answer: its events, a question if it has one, and the call's usage."""

    events: list
    clarify: str | None
    usage: dict = field(default_factory=dict)
    model: str = ""


def looks_like_log(line, items) -> bool:
    """Whether a line that isn't in the format is worth a fallback call."""
    return bool(_LOG_SIGNS.search(line)) or matcher.mentions(line, items)


def parse_free_text(text, sender_name, items, today, brands=()) -> Parsed:
    """Ask Claude for the events in free text. Raises claude_api.ClaudeError on failure.

    brands are the names taught with /brand. The events are as the model gave
    them, cleaned up. Pass them through grounding.ground_free_text before recording anything.
    """
    user = free_text_content(text, sender_name, items, today, brands)
    data, message = claude_api.complete_json(
        prompts.FREE_TEXT_PROMPT, user, prompts.FREE_TEXT_SCHEMA
    )
    events, clarify = normalise_free_text(data, {item["item_id"] for item in items})
    return Parsed(
        events, clarify, message.get("usage") or {}, message.get("model") or ""
    )


def free_text_content(text, sender_name, items, today, brands=()) -> str:
    """The per-message prompt. today is a date in Singapore time; brands are as for parse_free_text."""
    lines = [
        f"Sender: {sender_name}",
        f"Today: {today.isoformat()} ({today.strftime('%a')})",
        "Known items (id | name | base unit | aliases):",
    ]
    for item in items:
        aliases = ", ".join(item.get("aliases") or [])
        lines.append(
            f"{item['item_id']} | {item['name']} | {item['base_unit']} | {aliases}".rstrip()
        )
    if not items:
        lines.append("(none yet)")
    known = matcher.known_brands(items, brands)
    if known:
        lines.append("Known brands: " + ", ".join(known))
    lines += ["", "Message:", text]
    return "\n".join(lines)


def normalise_free_text(data, known_ids):
    """Clean the model's output into (FreeTextEvent list, clarify)."""
    events = []
    raw_events = data.get("events") if isinstance(data, dict) else None
    for raw in raw_events if isinstance(raw_events, list) else []:
        event = _normalise_event(raw, known_ids)
        if event is not None:
            events.append(event)
    clarify = _text(data.get("clarify")) if isinstance(data, dict) else None
    return events, clarify


def _normalise_event(raw, known_ids):
    if not isinstance(raw, dict):
        return None
    # Structured outputs don't guarantee enum capitalisation.
    action = (_text(raw.get("action")) or "").lower()
    name = _text(raw.get("item_name"))
    if action not in prompts.ACTIONS or not name:
        return None
    base_unit = (_text(raw.get("base_unit")) or "").lower()
    item_id = (_text(raw.get("item_id")) or "").lower()
    description = (_text(raw.get("description")) or "")[:MAX_DESCRIPTION_LENGTH]
    return FreeTextEvent(
        action=Action(action),
        item_id=item_id if item_id in known_ids else None,
        item_name=name[:MAX_NAME_LENGTH].strip(),
        base_unit=base_unit if base_unit in prompts.BASE_UNITS else "piece",
        quantity_text=_text(raw.get("quantity_text")),
        total_price=_positive(raw.get("total_price")),
        currency=_currency_code(raw.get("currency")),
        total_price_home=_positive(raw.get("total_price_home")),
        store=_text(raw.get("store")),
        brand=_text(raw.get("brand")),
        adds=action == Action.STOCK_COUNT and raw.get("adds_to_count") is True,
        expiry_text=_text(raw.get("expiry_text")),
        description=description.strip() or None,
    )


def _currency_code(value):
    """The model's currency as a code: "MYR", or "RM" read as MYR. None for anything that isn't one."""
    written = _text(value)
    if not written:
        return None
    code = currency.code_for(written)
    if code:
        return code
    return written.upper() if re.fullmatch(r"[A-Za-z]{3}", written) else None


def _positive(value):
    return value if is_positive(value) else None


def _text(value):
    if not isinstance(value, str):
        return None
    return value.strip() or None
