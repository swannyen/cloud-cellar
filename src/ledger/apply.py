"""Record entries in the ledger: resolve the item, work out the quantity, record, replay (PLAN.md §4.2).

An entry (common.datatypes.Entry) is one thing that happened to one item. It
comes from the format parser or, through ai.grounding, from the AI free-text
fallback. apply_entries says what became of each one (ledger.outcomes); the bot
turns that into reply text.
"""

import copy
import logging
from dataclasses import dataclass, replace
from functools import cached_property

from ai import calls
from ai.claude_api import ClaudeError
from common import settings, timeutil
from common.actions import PRICED_ACTIONS, STOCKED_ACTIONS, Action
from common.datatypes import (
    NO_AMOUNT,
    ONE_PACK,
    Amount,
    Event,
    PendingMatch,
    QuantityKind,
    Sender,
)
from common.limits import MAX_BRANDS, MAX_RAW_TEXT
from common.problems import Problem
from ledger import items as item_rules
from ledger import model, pricing, rates
from ledger.outcomes import Applied, Recorded, Rejected
from parsing import currency, dates, matcher, quantity
from storage import keys, store

logger = logging.getLogger()

# How an entry's item was found: "exact" or "fuzzy" by the matcher, "ai" for an
# existing item the AI picked, "new" for an item the AI had us create.
AI_PATHS = ("ai", "new")
GUESSES = ("fuzzy", "ai")  # recorded straight away, then confirmed with a button
# Lines not recorded that /stats doesn't count as rejected: the AI call failed, not the line.
NOT_COUNTED = (Problem.LOOKUP_FAILED,)
# What is cached on an item, worked out from its events (see recompute).
CACHED_FIELDS = ("status", "stock_est", "last_event_at", "pack_size", "brands")
# The actions that carry a quantity.
_COUNTED_ACTIONS = (Action.BOUGHT, Action.USED, Action.STOCK_COUNT, Action.PRICE_CHECK)


class _Rejection(Exception):
    """Raised by a step that finds an entry can't be recorded."""

    def __init__(self, problem, entry, item=None, guessed=None):
        super().__init__(problem.value)
        # A snapshot: later entries of the message may change the item.
        self.outcome = Rejected(problem, entry, copy.deepcopy(item), guessed)


@dataclass
class _Message:  # pylint: disable=too-many-instance-attributes
    """What every entry of one message shares."""

    items: list
    brands: tuple
    sender: Sender
    update_id: int
    at: str  # when the message was sent, ISO UTC
    applied: Applied
    rate_book: rates.RateBook


class _History:  # pylint: disable=too-few-public-methods
    """An item's events as they stood before this entry: read once, and only if a step needs them.

    The item is recomputed afterwards from a fresh read (see refresh_item), so
    that an entry recorded by another message at the same moment is counted too.
    """

    def __init__(self, item_id):
        self._item_id = item_id

    @cached_property
    def events(self) -> list:
        return store.list_events(self._item_id)


def apply_entries(  # pylint: disable=too-many-arguments
    entries, *, items, sender, update_id, at, brands=(), applied=None
) -> Applied:
    """Record each entry, and say what became of it.

    items is the tracked-item list; items created here are added to it. brands
    are the names taught with /brand. at is when the message was sent, as an ISO
    UTC string. Pass applied to still know what was recorded if this raises part-way.

    Nothing is recorded for an entry whose phrase isn't a household product, or
    whose quantity or date can't be worked out without guessing, or for a count
    whose quantity was written but can't be read, or for a line in the format
    whose expiry isn't a real date. Those come back as Rejected, with the Problem.
    """
    applied = Applied() if applied is None else applied
    # Exchange rates are looked up only if an entry needs one.
    rate_book = rates.RateBook(today=timeutil.sgt_date(at))
    message = _Message(items, brands, sender, update_id, at, applied, rate_book)
    for index, entry in enumerate(entries):
        try:
            # A copy: resolving may take a brand off the phrase.
            outcome = _apply_one(replace(entry), index, message)
        except _Rejection as rejection:
            outcome = rejection.outcome
            if outcome.problem not in NOT_COUNTED:
                applied.counts["lines_rejected"] += 1
        applied.outcomes.append(outcome)
    return applied


def _apply_one(entry, index, message) -> Recorded:
    """Record one entry. Raises _Rejection if it can't be."""
    # Checked first, so that a line that won't be recorded doesn't cost an AI call or make a new item.
    happened = _when_it_happened(entry, message.at)
    expires_on = _expiry_date(entry, happened)
    item, how = _resolve(entry, message)
    guessed = entry.phrase if how in GUESSES else None
    if entry.action == Action.STOCK_COUNT and "quantity" in entry.missed:
        # Taken as one pack, a count would replace the real figure with it.
        raise _Rejection(Problem.COUNT_UNREAD, entry, item, guessed)
    history = _History(item["item_id"])
    amount = _amount(entry, item, history)
    if isinstance(amount, Problem):
        raise _Rejection(amount, entry, item, guessed)
    if not entry.free_text:
        message.applied.counts["lines_structured"] += 1
    event = _event(entry, amount, message, happened, how, expires_on)
    _add_home_price(event, entry, message.rate_book)
    # Before the entry is written, so it only meets earlier prices.
    verdict, in_home = _price_verdict(event, history)
    stock_before = item.get("stock_est")
    _write(item, event, entry, index, message, guessed)
    return Recorded(
        index=index,
        # A snapshot: the reply says how the item stood after this entry, not after the whole message.
        item=copy.deepcopy(item),
        event=event,
        created=how == "new",
        guessed=guessed,
        missed=entry.missed,
        verdict=verdict,
        in_home=in_home,
        already_counted=bool(event.action == Action.BOUGHT and event.logged_at)
        and item.get("stock_est") == stock_before,
        untracked=entry.untracked_currency,
    )


def _write(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    item, event, entry, index, message, guessed
):
    """Store the event, then everything that follows from it."""
    event.sk = keys.event_sk(event.at, message.update_id, index)
    store.put_event(item["item_id"], event)
    message.applied.recorded.append(item["name"])  # from here on it is in the table
    remember_for_undo(item, event)
    if entry.store_is_new:
        store.save_store(item_rules.slugify(entry.store), entry.store, message.at)
    refresh_item(item)
    if guessed:
        # A wrong guess is put right with one tap: see confirm_same and split_into_new_item.
        store.put_pending(
            message.update_id,
            index,
            PendingMatch(
                phrase=entry.phrase,
                matched_item_id=item["item_id"],
                event_pk=keys.event_pk(item["item_id"]),
                event_sk=event.sk,
                base_unit=_typed_unit(entry) or item["base_unit"],
            ),
        )


# --- Items: kept up to date from their events --------------------------------------


def refresh_item(item) -> bool:
    """Recompute the item's cached state from its events, and save just that. An item with no events left is removed."""
    events = store.list_events(item["item_id"])
    if not events:
        store.delete_item(item["item_id"])
        return False
    recompute(item, events)
    return store.set_item_fields(
        item["item_id"], {name: item.get(name) for name in CACHED_FIELDS}
    )


def recompute(item, events) -> model.StockHistory:
    """Work out everything cached on an item from its events: pack size, brands, stock and status.

    Returns the replayed history, for callers that want more from it (brands left, what to use next).
    """
    _update_pack_size(item, events)
    _update_brands(item, events)
    history = model.StockHistory(events, item.get("pack_size"), item["base_unit"])
    item.update(history.state())
    return history


def remember_for_undo(item, event):
    """Keep a pointer to the event for its sender's /undo (see keys.recent_sk)."""
    logged_at = event.logged_at or event.at
    store.add_recent_event(
        event.user_id,
        keys.recent_sk(logged_at, event.sk),
        {
            "event_pk": keys.event_pk(item["item_id"]),
            "event_sk": event.sk,
            "item_name": item["name"],
            "at": logged_at,
        },
    )


def confirm_same(pending):
    """ "Same item" was tapped: the guessed phrase becomes an alias. Returns the item, or None if it is gone."""
    item = store.get_item(pending.matched_item_id)
    if item is None:
        return None
    item_rules.teach_alias(item, pending.phrase)
    return item


def split_into_new_item(pending):
    """ "New item" was tapped: make an item from the phrase and move the guessed event to it.

    Returns the new item, or None if the event has been undone in the meantime.
    """
    event = store.get_event(pending.event_pk, pending.event_sk)
    if event is None:
        return None
    items = store.list_items()
    old = item_rules.by_id(items, pending.matched_item_id)
    # Someone may have made the item already, by tapping the same button under another entry.
    found = matcher.match(pending.phrase, items)
    if found and found[1] == "exact" and found[0] != pending.matched_item_id:
        new = item_rules.by_id(items, found[0])
    else:
        new = item_rules.create_item(
            item_rules.new_item_name(pending.phrase), pending.base_unit, items, event.at
        )
    store.put_event(new["item_id"], event)
    store.delete_event(pending.event_pk, pending.event_sk)
    refresh_item(new)
    if old:
        refresh_item(old)
    # /undo has to find the event where it lives now.
    if any(
        recent["event_sk"] == event.sk
        for recent in store.list_recent_events(event.user_id)
    ):
        remember_for_undo(new, event)
    return new


# --- The steps of recording one entry ------------------------------------------------


def _when_it_happened(entry, at) -> str:
    """The time to record an entry at, as an ISO UTC string. Raises _Rejection for a date that can't be used.

    That is when it was sent, unless a date is written on it. A date has no
    time, so it is noon in Singapore: the middle of that day, whatever the zone.
    """
    if not entry.on:
        return at
    today = timeutil.sgt_date(at)
    day = dates.resolve_date(entry.on, today)
    if isinstance(day, Problem):
        raise _Rejection(day, entry)
    return at if day == today else timeutil.sgt_noon(day)


def _expiry_date(entry, happened):
    """The entry's expiry as an ISO date, or None.

    Only purchases and counts keep one: they are what is at home. A date with no
    year, or "exp 5d", goes by the day the entry happened. A date that doesn't
    exist rejects a line in the format; on free text the rest of what was said still counts.
    """
    if not entry.expiry or entry.action not in STOCKED_ACTIONS:
        return None
    day = dates.resolve_expiry(entry.expiry, timeutil.sgt_date(happened))
    if day is not Problem.BAD_EXPIRY:
        return day.isoformat()
    if not entry.free_text:
        raise _Rejection(Problem.BAD_EXPIRY, entry)
    entry.missed = (*entry.missed, "expiry")
    return None


def _resolve(entry, message):
    """(item, how) for an entry. Raises _Rejection if the lookup fails or the phrase isn't a product."""
    resolve = _resolve_named if entry.free_text else _resolve_format
    try:
        item, how = resolve(entry, message)
    except ClaudeError:
        # The other lines of the message are still recorded.
        logger.exception("update %s: item match failed", message.update_id)
        raise _Rejection(Problem.LOOKUP_FAILED, entry) from None
    if how in AI_PATHS and not entry.free_text:
        message.applied.counts["ai_match_calls"] += 1
    if item is None:
        raise _Rejection(Problem.NOT_A_PRODUCT, entry)
    return item, how


def _resolve_format(entry, message):
    """(item, how) for a format entry: the matcher first, the AI item match only if it can't decide.

    item is None when the AI says the phrase isn't a household product. Items
    created here are added to message.items. A known brand at the front of the
    phrase is moved to the entry's brand.
    """
    items = message.items
    found, phrase = _without_brand(entry, message)
    if found:
        return item_rules.by_id(items, found[0]), found[1]
    answer = calls.match_item(phrase, items)
    if answer.item_id:
        return item_rules.by_id(items, answer.item_id), "ai"
    if not answer.name:
        return None, "ai"
    # The model sometimes returns no ID for an item it has named exactly as we know it.
    known = matcher.match(answer.name, items)
    if known and known[1] == "exact":
        return item_rules.by_id(items, known[0]), "ai"
    # A unit typed in the message says more about the product than the model's guess.
    base_unit = _typed_unit(entry) or answer.base_unit
    new = item_rules.create_item(answer.name, base_unit, items, message.at, phrase)
    return new, "new"


def _resolve_named(entry, message):
    """(item, how) for a free-text entry. The fallback has already matched
    the item or named a new one, so the small AI match isn't called again."""
    items = message.items
    found, phrase = _without_brand(entry, message)
    # Wording we already know beats the model's pick.
    if found and found[1] == "exact":
        return item_rules.by_id(items, found[0]), "exact"
    if entry.item_id:
        # A brand on its own ("Mama Lemon") is nothing to point out or to learn as a name.
        only_brand = matcher.normalise(phrase) == matcher.normalise(entry.brand or "")
        return item_rules.by_id(items, entry.item_id), "exact" if only_brand else "ai"
    base_unit = _typed_unit(entry) or entry.base_unit
    return item_rules.create_item(phrase, base_unit, items, message.at), "new"


def _without_brand(entry, message):
    """Match the entry's phrase, moving a known brand from its front to entry.brand,
    and packaging words ("refill pack") from either end to its description.

    A phrase that is a known name as it stands is left whole. Returns (match or
    None, the phrase that was matched).
    """
    found, phrase, brand = matcher.match_phrase(
        entry.phrase, message.items, message.brands
    )
    if brand:
        entry.phrase = phrase
        entry.brand = entry.brand or brand
    if found and found[1] == "exact":
        return found, phrase
    rest, packaging = matcher.split_packaging(phrase)
    if packaging is None:
        return found, phrase
    entry.phrase = rest
    entry.description = " ".join(filter(None, [entry.description, packaging]))
    return matcher.match(rest, message.items), rest


def _amount(entry, item, history) -> Amount | Problem:
    """The entry's total for this item (see quantity.resolve_quantity), or the Problem why it can't be known."""
    if entry.action not in _COUNTED_ACTIONS:
        return NO_AMOUNT
    amount = quantity.resolve_quantity(
        entry.quantity, item["base_unit"], item.get("pack_size")
    )
    written = entry.quantity or ONE_PACK
    if (
        entry.action == Action.USED
        and written.kind == QuantityKind.PACKS
        and amount is not Problem.UNCLEAR_COUNT
    ):
        # Packs used are the next ones to be used, at their own size: "/used aesop hand wash" is its 500 g bottle.
        stock = model.StockHistory(
            history.events, item.get("pack_size"), item["base_unit"]
        )
        by_pack = stock.packs_amount(written.packs, entry.brand)
        if by_pack:
            qty, size = by_pack
            # With packs of different sizes, a count of packs times one size would be wrong, so only the total is kept.
            return Amount(qty, written.packs if size else None)
    return amount


def _typed_unit(entry):
    return entry.quantity.unit if entry.quantity else None


def _event(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    entry, amount, message, happened, how, expires_on
) -> Event:
    total_price = round(entry.total_price, 2) if entry.total_price else None
    home = settings.get().home_currency
    return Event(
        action=entry.action,
        at=happened,
        qty=amount.qty,
        packs=amount.packs,
        units_per_pack=amount.units_per_pack,
        total_price=total_price,
        unit_price=(
            round(total_price / amount.qty, 6) if total_price and amount.qty else None
        ),
        currency=(entry.currency or home) if total_price else home,
        home_currency=home,
        store=entry.store,
        brand=entry.brand,
        # "I have another 3": added to the count, not a new count.
        adds=True if entry.adds else None,
        expires_on=expires_on,
        # "pink", "green tea fragrance": what tells this pack from the others, on what is at home;
        # "refill pack": what was paid or seen, on a price.
        description=(
            entry.description
            if entry.action in STOCKED_ACTIONS or entry.action in PRICED_ACTIONS
            else None
        ),
        user_id=message.sender.id,
        user_name=message.sender.name,
        raw_text=entry.raw[:MAX_RAW_TEXT],
        source="chat",
        parse_path=_parse_path(entry, how),
        # Only on an entry dated in the past.
        logged_at=message.at if happened != message.at else None,
    )


def _add_home_price(event, entry, rate_book):
    """Put a foreign price into the base currency (PLAN.md §8.5), on the event.

    A base-currency price written beside it is used as written. Otherwise the
    rate comes from rate_book, for the day the entry happened. With no rate to be
    had, the event keeps only its own currency's price.
    """
    total = event.total_price
    if not total or event.currency == event.home_currency:
        return
    day = timeutil.sgt_date(event.at)
    written = entry.total_price_home
    if written:
        home_total = written
        rate = {
            "fx_to_home": currency.rate_figure(written / total),
            "fx_date": day.isoformat(),
            "fx_source": rates.WRITTEN,
        }
    else:
        rate = rate_book.rate(event.currency, day)
        if rate is None:
            return
        home_total = total * rate["fx_to_home"]
    event.fx_to_home = rate["fx_to_home"]
    event.fx_date = rate["fx_date"]
    event.fx_source = rate["fx_source"]
    event.total_price_home = round(home_total, 2)
    event.unit_price_home = round(home_total / event.qty, 6) if event.qty else None


def _price_verdict(event, history):
    """How the entry's price compares with the item's earlier ones: (verdict, in_home).

    verdict is against earlier prices in the same currency, or None if there is no
    unit price to compare. in_home is PriceBook.home_comparison, for a foreign price.
    """
    if event.action not in PRICED_ACTIONS or not event.unit_price:
        return None, None
    book = pricing.PriceBook(history.events, timeutil.epoch(event.at))
    verdict = pricing.verdict(event.unit_price, book.points(event.currency))
    return verdict, book.home_comparison(event)


def _parse_path(entry, how) -> str:
    """What it took to read the entry: the format alone, the small AI match, or the full AI parse."""
    if entry.free_text:
        return "ai_full"
    return "ai_match" if how in AI_PATHS else "structured"


def _update_pack_size(item, events):
    """The pack size follows the newest "2x10" entry or /set, whichever came later.

    Working it out from the events means undoing a mistyped "2x100" also undoes its pack size.
    """
    size, when = model.latest_pack_size(events)
    set_at = item.get("pack_size_set_at")
    if size and (not set_at or when > set_at):
        item["pack_size"] = size
    elif not set_at:
        item.pop("pack_size", None)


def _update_brands(item, events):
    """The brands recorded on the item's entries, oldest first.

    The matcher drops them from the front of a phrase, and /listbrands shows them.
    """
    brands = []
    for event in events:
        brand = event.brand
        if brand and matcher.plain(brand) not in {
            matcher.plain(known) for known in brands
        }:
            brands.append(brand)
    if brands:
        item["brands"] = brands[-MAX_BRANDS:]
    else:
        item.pop("brands", None)
