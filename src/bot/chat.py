"""Chat messages: every line through the pipeline in PLAN.md §5 (format first, AI last), then one reply.

Lines in the format are read by code. Free-text lines that look like a log go to
the AI fallback, and only what the message really says is kept (ai.grounding).
Everything read is recorded by ledger.apply, and the reply says what became of each line.
"""

import logging
from collections import Counter
from dataclasses import dataclass
from enum import Enum, auto
from functools import cached_property

from ai import calls, grounding
from ai.claude_api import ClaudeError
from bot import buttons, replies
from common import settings, timeutil
from common.datatypes import Entry, Sender
from common.problems import Problem
from ledger import apply
from parsing import currency, matcher, structured
from storage import store

logger = logging.getLogger()

# What a line that can't be recorded gets said about it, beyond its own reply line.
_HINTS = {
    Problem.BAD_DATE: replies.DATE_HINT,
    Problem.BAD_EXPIRY: replies.EXPIRY_HINT,
    Problem.NO_PRICE: replies.NO_PRICE_HINT,
}


class LineKind(Enum):
    """How a line of a chat message is handled."""

    # Ordinary chat: no reply.
    CHAT = auto()
    # Read by code.
    ENTRY = auto()
    # For the AI fallback.
    FREE_TEXT = auto()
    # Starts with a keyword but can't be read; the AI fallback tries it too.
    ATTEMPT = auto()
    # Can't be recorded, for the reason in Line.problem.
    REJECTED = auto()


@dataclass(frozen=True)
class Line:
    """One line of a chat message, sorted (see read_line)."""

    text: str
    kind: LineKind
    entry: Entry | None = None
    problem: Problem | None = None
    untracked: str | None = None  # the currency, for Problem.UNTRACKED_CURRENCY


class Lookups:
    """Saved stores and taught unit words and brands, read from the table only if a line needs them."""

    @cached_property
    def brands(self):
        return store.list_brands()

    @cached_property
    def stores(self):
        return store.list_stores()

    @cached_property
    def units(self):
        return store.list_units()


@dataclass(frozen=True)
class _Chat:
    """What every step of handling one chat message shares."""

    update_id: int
    sender: Sender
    sent_at: int  # epoch seconds
    items: list
    lookups: Lookups


@dataclass(frozen=True)
class _FreeText:
    """What the AI fallback made of a message's free-text lines."""

    entries: list
    notes: list  # its question, or a note about a shared total
    unread: int  # attempts at the format that the AI couldn't read either
    called: bool  # whether a call was made and answered


def handle(update_id, text, sender, sent_at, applied):
    """The reply to a chat message, or None for ordinary chat, and its button rows.

    sent_at is epoch seconds. applied (ledger.outcomes.Applied) is filled in as
    entries are recorded, so the caller can tell what was if this raises part-way.
    """
    chat = _Chat(update_id, sender, sent_at, store.list_items(), Lookups())
    lines = [
        read_line(line, chat.items, chat.lookups)
        for line in filter(None, (line.strip() for line in text.splitlines()))
    ]
    if all(line.kind is LineKind.CHAT for line in lines):
        return None, []
    rejected = Counter(line.problem for line in lines if line.kind is LineKind.REJECTED)
    free = _free_text(chat, lines)
    rejected[Problem.UNREADABLE] += free.unread
    entries = [line.entry for line in lines if line.kind is LineKind.ENTRY]
    entries += free.entries
    reply_lines = _record(chat, entries, applied)
    counts = Counter({"ai_full_calls": 1} if free.called else {})
    counts.update(applied.counts)
    counts["lines_rejected"] += sum(rejected.values())
    logger.info(
        "update %s: %s, %s",
        update_id,
        [str(entry.action) for entry in entries],
        dict(counts),
    )
    _count(sent_at, counts)
    notes = free.notes + _hints(rejected, lines, reply_lines)
    rows = buttons.confirm_rows(applied, update_id) if entries else []
    return "\n".join(reply_lines + notes) or None, rows


def read_line(text, items, lookups) -> Line:
    """Sort one line: an entry, a line for the AI, a line that can't be recorded, or ordinary chat.

    An attempt is a line that starts with a keyword but can't be read as the
    format; like free text, it goes to the AI fallback.
    """
    if structured.has_keyword(text):
        result = structured.parse_line(text, lookups.stores, lookups.units)
        if isinstance(result, Entry):
            return Line(text, LineKind.ENTRY, entry=result)
        if result is None:
            return Line(text, LineKind.CHAT)  # a keyword with nothing after it
        if result is Problem.UNREADABLE:
            # "+ 2 3" has no words for the AI to work with either.
            if structured.has_words(text):
                return Line(text, LineKind.ATTEMPT)
            return Line(text, LineKind.REJECTED, problem=Problem.UNREADABLE)
        untracked = (
            currency.untracked_in(text)
            if result is Problem.UNTRACKED_CURRENCY
            else None
        )
        return Line(text, LineKind.REJECTED, problem=result, untracked=untracked)
    if any(character.isdigit() for character in text):
        # No keyword, but clearly a purchase: a price, and an item we know by exactly that name.
        guess = structured.parse_bought(text, lookups.stores, lookups.units)
        if isinstance(guess, Entry) and guess.total_price is not None:
            found = matcher.match_phrase(guess.phrase, items, lookups.brands)[0]
            if found and found[1] == "exact":
                return Line(text, LineKind.ENTRY, entry=guess)
    if calls.looks_like_log(text, items):
        return Line(text, LineKind.FREE_TEXT)
    return Line(text, LineKind.CHAT)


def _free_text(chat, lines) -> _FreeText:
    """Send the free-text lines, and the attempts at the format, to the AI fallback in one call."""
    texts = [
        line.text
        for line in lines
        if line.kind in (LineKind.FREE_TEXT, LineKind.ATTEMPT)
    ]
    if not texts:
        return _FreeText([], [], 0, False)
    if not settings.get().free_text_ai:
        return _FreeText([], [], len(texts), False)
    found, said = _read_free_text(chat, "\n".join(texts))
    attempts = sum(line.kind is LineKind.ATTEMPT for line in lines)
    # Tried the format, and the AI couldn't read it either.
    unread = attempts if not found and not said else 0
    return _FreeText(found or [], said, unread, found is not None)


def _read_free_text(chat, text):
    """Ask the AI fallback what the free-text lines say.

    Returns (entries, lines to add to the reply). entries is None if the call failed.
    """
    lookups = chat.lookups
    today = timeutil.sgt_date_at(chat.sent_at)
    try:
        parsed = calls.parse_free_text(
            text, chat.sender.name, chat.items, today, lookups.brands
        )
    except ClaudeError:
        # Lines in the format are still recorded.
        logger.exception("update %s: free-text fallback failed", chat.update_id)
        return None, [replies.FREE_TEXT_FAILED]
    logger.info(
        "update %s: free text, tokens in/out %s/%s",
        chat.update_id,
        parsed.usage.get("input_tokens"),
        parsed.usage.get("output_tokens"),
    )
    # Only what is written in the message survives: see ai.grounding.
    brands = matcher.known_brands(chat.items, lookups.brands)
    entries = grounding.ground_free_text(
        parsed.events, text, lookups.stores, lookups.units, brands
    )
    notes = [parsed.clarify] if parsed.clarify else []
    shared = grounding.shared_totals(parsed.events, text)
    if shared:
        notes.append(replies.shared_total(shared))
    return entries, notes


def _record(chat, entries, applied) -> list:
    """Record the entries, and return the reply lines that say what became of them."""
    if not entries:
        return []
    apply.apply_entries(
        entries,
        items=chat.items,
        brands=chat.lookups.brands,
        sender=chat.sender,
        update_id=chat.update_id,
        at=timeutil.iso_utc(chat.sent_at),
        applied=applied,
    )
    return replies.outcome_lines(applied.outcomes)


def _hints(rejected, lines, reply_lines) -> list:
    """What to say about lines that can't be recorded, in a fixed order, the format hint last.

    The expiry hint isn't repeated if a free-text entry already got it.
    """
    hints = [
        hint
        for problem, hint in _HINTS.items()
        if rejected[problem]
        and not (problem is Problem.BAD_EXPIRY and hint in reply_lines)
    ]
    untracked = (line.untracked for line in lines if line.untracked)
    hints += [replies.untracked_currency(code) for code in dict.fromkeys(untracked)]
    if rejected[Problem.UNREADABLE]:
        hints.append(replies.FORMAT_HINT)
    return hints


def _count(sent_at, counts):
    """Add to the month's /stats counters. The entries are already recorded, so a failure here is only logged."""
    try:
        store.add_stats(timeutil.month_key(sent_at), counts)
    except Exception:  # pylint: disable=broad-exception-caught
        # The reply matters more than the count.
        logger.exception("failed to update the stats counters")
