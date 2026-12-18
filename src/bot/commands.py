"""Slash commands (PLAN.md §8.4).

Phase 1a: /listitems, /list, /items, /undo, /alias, /rename, /set, /unit, /brand, /listbrands, /forget, /stats,
/help, /ping. Phase 2: /price. Brought forward from Phase 5: /use (what to use next, by expiry date).
Phase 4: /price by currency.
(/add, /bought, /used and /stocktake are entries, not commands: bot/chat.py sends them through the format parser.)
"""

import re
from dataclasses import dataclass
from typing import NamedTuple

from bot import replies
from common import timeutil
from common.datatypes import Quantity, Sender
from common.limits import MAX_ALIASES, MAX_BRAND_LENGTH, MAX_NAME_LENGTH
from common.problems import Problem
from ledger import apply, pricing
from parsing import matcher, quantity, stores
from parsing.structured import WORDS
from storage import keys, store

UNDO_WINDOW_SECONDS = 24 * 60 * 60
LATER_PHASES = ("/status", "/expiring")


@dataclass(frozen=True)
class Call:
    """One command as sent: what follows the command word, who sent it, and when (epoch seconds)."""

    args: str
    sender: Sender
    now: int


def handle(text, sender, now):
    """Return the reply for a command, or None to stay silent. now is epoch seconds."""
    name, *rest = text.split(None, 1)
    command = name.split("@")[0].lower()  # "/items@BotName" -> "/items"
    if command in LATER_PHASES:
        return replies.NOT_AVAILABLE_YET
    run = COMMANDS.get(command)
    return run(Call(rest[0] if rest else "", sender, now)) if run else None


# --- Looking ------------------------------------------------------------------------


def _ping(_call) -> str:
    return "pong"


def _help(_call) -> str:
    return replies.HELP


def _items(_call) -> str:
    return replies.items_list(store.list_items())


def _list_items(_call) -> str:
    return replies.cellar(store.list_items())


def _stats(call) -> str:
    month = timeutil.month_key(call.now)
    return replies.stats(month, store.get_stats(month))


def _list(call) -> str:
    """/list <item>: how much of one item is left, and of which brands."""
    target = " ".join(call.args.split())
    if not target:
        # /list on its own is kept for the shopping list (Phase 3).
        return replies.LIST_USAGE
    item = _find_item(target, store.list_items(), close=True)
    if item is None:
        return replies.unknown_item(target)
    # Worked out from the entries here rather than read from the item, so the total and the brands always agree.
    history = apply.recompute(item, store.list_events(item["item_id"]))
    return replies.item_detail(item, history.brands_left())


def _use(call) -> str:
    """/use <item>: which of what is at home to use next, the one that expires first."""
    target = " ".join(call.args.split())
    if not target:
        return replies.USE_USAGE
    item = _find_item(target, store.list_items(), close=True)
    if item is None:
        return replies.unknown_item(target)
    history = apply.recompute(item, store.list_events(item["item_id"]))
    today = timeutil.sgt_date_at(call.now)
    return replies.use_next(item, history.batches_left(), today)


def _price(call) -> str:
    """/price [brand] <item> [amount]: one item's best, usual and latest prices.

    With a known brand at either end of the item's name, only that brand's
    prices count. With an amount ("500ml", "30 rolls", "3 packs", "2x10"), each
    price is shown as what that much would cost at it. The amount is read as on
    an entry line: a number on its own is packs, so it needs the item's pack size.
    """
    target = " ".join(call.args.split())
    if not target:
        return replies.PRICE_USAGE
    asked = _price_request(target, store.list_items())
    if asked.name is None:
        return replies.PRICE_USAGE
    item = asked.item
    if item is None:
        return replies.unknown_item(asked.name)
    amount = None
    if asked.amount is not None:
        amount = quantity.resolve_quantity(
            asked.amount, item["base_unit"], item.get("pack_size")
        )
        if isinstance(amount, Problem):
            return replies.price_amount_problem(item, amount, asked.amount)
    events = store.list_events(item["item_id"])
    if asked.brand:
        wanted = matcher.plain(asked.brand)
        events = [
            event for event in events if matcher.plain(event.brand or "") == wanted
        ]
    book = pricing.PriceBook(events, call.now)
    by_currency = [(code, book.points(code)) for code in book.currencies()]
    return replies.price_book(
        item, by_currency, book.cheapest_anywhere(), amount, asked.brand
    )


class _PriceRequest(NamedTuple):
    """What follows /price. item is None if nothing fits; name is None if it can't be read."""

    item: dict | None
    brand: str | None = None
    amount: Quantity | None = None
    name: str | None = None


def _price_request(target, items) -> _PriceRequest:
    """The item, brand and amount asked about.

    An item named exactly as written wins, numbers and all ("100 plus"). Else
    the amount is taken off, and the rest is the item and maybe its brand.
    A price, two amounts, or an amount with no item can't be read.
    """
    name, amount = target, None
    if _find_item(target, items) is None and any(
        character.isdigit() for character in target
    ):
        parts = quantity.read_parts(target, store.list_units())
        if parts is None or parts.prices or not parts.words:
            return _PriceRequest(None)
        if parts.quantities:
            name, amount = " ".join(parts.words), parts.quantities[0]
    item, brand = _item_and_brand(name, items)
    return _PriceRequest(item, brand, amount, name)


def _item_and_brand(name, items):
    """(item or None, brand or None): what a name means, with a known brand at either end of it."""
    item = _find_item(name, items)
    if item is None:
        known = matcher.known_brands(items, store.list_brands())
        brand, rest = matcher.split_brand(name, known)
        found = _find_item(rest, items, close=True) if brand else None
        if found is not None:
            return found, brand
    return item or _find_item(name, items, close=True), None


def _list_brands(_call=None) -> str:
    """/listbrands: every brand on something we have logged, and every brand taught with /brand."""
    brands = {}  # plain spelling -> [the brand as written, the items it is on]
    for item in store.list_items():
        for brand in item.get("brands", []):
            brands.setdefault(matcher.plain(brand), [brand, []])[1].append(item["name"])
    for brand in store.list_brands():
        brands.setdefault(matcher.plain(brand), [brand, []])
    return replies.brands_list(brands.values())


# --- Fixing ---------------------------------------------------------------------------


def _undo(call) -> str:
    """Remove the caller's newest entry from the last 24 hours. Sending it again steps back one more."""
    sender = call.sender
    recent = [
        record
        for record in store.list_recent_events(sender.id)
        if "at" in record
        and call.now - timeutil.epoch(record["at"]) <= UNDO_WINDOW_SECONDS
    ]
    for record in reversed(recent):
        store.delete_recent_event(sender.id, record["sk"])
        pk, sk = record["event_pk"], record["event_sk"]
        event = store.get_event(pk, sk)
        if event is None:
            continue  # already gone, so step back to the one before
        item = store.get_item(keys.item_id_of(pk))
        # Said before the event goes, while it can still be described.
        what = replies.summary(item, event) if item else record.get("summary")
        store.delete_event(pk, sk)
        if item is not None:
            apply.refresh_item(item)
        # The item may have been renamed since the entry was logged.
        return replies.undone(item["name"] if item else record["item_name"], what)
    return replies.NOTHING_TO_UNDO


def _alias(call) -> str:
    """/alias <phrase> = <item>: make the phrase mean that item, and no other."""
    phrase, equals, target = call.args.partition("=")
    alias = matcher.normalise(phrase)
    if not equals or not alias or not target.strip():
        return replies.ALIAS_USAGE
    items = store.list_items()
    item = _find_item(target, items)
    if item is None:
        return replies.unknown_item(target.strip())
    others = [other for other in items if other is not item]
    for other in others:
        if alias == matcher.normalise(other["name"]):
            return replies.alias_is_a_name(alias, other)
    if alias in matcher.names(item):
        return replies.alias_already(alias, item)
    if len(item["aliases"]) >= MAX_ALIASES:
        return replies.alias_full(item, MAX_ALIASES)
    previous = None
    for other in others:
        if _forget_spellings(other, alias):
            previous = other
    if not store.add_alias(item["item_id"], alias, MAX_ALIASES):
        # Taught or filled up by someone else in the meantime.
        item = store.get_item(item["item_id"]) or item
        if alias in item["aliases"]:
            return replies.alias_already(alias, item)
        return replies.alias_full(item, MAX_ALIASES)
    return replies.alias_saved(alias, item, previous)


def _rename(call) -> str:
    """/rename <item> = <new name>: change what an item is called. Its ID and its entries stay as they are."""
    target, equals, new = call.args.partition("=")
    name = " ".join(new.split())
    name = name[:1].upper() + name[1:]
    wanted = matcher.normalise(name)
    if (
        not equals
        or not target.strip()
        or not wanted
        or "=" in name
        or len(name) > MAX_NAME_LENGTH
    ):
        return replies.RENAME_USAGE
    items = store.list_items()
    item = _find_item(target, items)
    if item is None:
        return replies.unknown_item(target.strip())
    if name == item["name"]:
        return replies.already_named(item)
    for other in items:
        if other is not item and wanted in matcher.names(other):
            return replies.name_taken(name, other)
    old_name = item["name"]
    item["name"] = name
    store.set_item_fields(item["item_id"], {"name": name})
    # The name covers this spelling now, so it needn't be kept as another name as well.
    _forget_spellings(item, wanted)
    # The old name isn't kept: an item is mostly renamed because the old name was wrong for it.
    return replies.renamed(
        old_name, item, same_words=matcher.normalise(old_name) == wanted
    )


def _set(call) -> str:
    """/set <item> pack <n>: how many base units one pack of the item holds, e.g. "pack 10" or "pack 5kg"."""
    match = re.fullmatch(
        r"(.+?)\s+pack\s+(\d+(?:\.\d+)?)\s*([^\W\d_]*)",
        call.args.strip(),
        re.IGNORECASE,
    )
    if not match:
        return replies.SET_USAGE
    target, number, word = match.groups()
    item = _find_item(target, store.list_items())
    if item is None:
        return replies.unknown_item(target.strip())
    unit = (
        quantity.unit_word(word, store.list_units()) if word else (item["base_unit"], 1)
    )
    if unit is None or unit[0] == quantity.PACK or float(number) <= 0:
        return replies.SET_USAGE
    if not quantity.unit_fits(unit[0], item["base_unit"]):
        return replies.wrong_unit(item)
    size = float(number) * unit[1]
    item["pack_size"] = int(size) if size.is_integer() else size
    # Later than any "2x10" entry so far, so this is the size that counts until the next one.
    item["pack_size_set_at"] = timeutil.iso_utc(call.now)
    store.set_item_fields(
        item["item_id"],
        {"pack_size": item["pack_size"], "pack_size_set_at": item["pack_size_set_at"]},
    )
    return replies.pack_size_set(item)


# --- Teaching -------------------------------------------------------------------------


def _unit(call) -> str:
    """/unit <word> = <unit word>: teach a word people put after a number, e.g. "sticks = pcs"."""
    word, equals, target = (part.strip().lower() for part in call.args.partition("="))
    if not equals or not word.isalpha() or not target:
        return replies.UNIT_USAGE
    if quantity.unit_word(target) is None:
        return replies.unit_unknown(target)
    if word in quantity.UNIT_WORDS or word in WORDS:
        return replies.unit_taken(word)
    store.save_unit(word, target, call.sender.name)
    return replies.unit_saved(word, target)


def _brand(call) -> str:
    """/brand <name>: teach a brand, so "kans facial masks" is read as facial masks, brand kans."""
    name = " ".join(call.args.split())
    known = store.list_brands()
    if not name:
        return _list_brands() if known else replies.BRAND_USAGE
    brand_id = matcher.plain(name)
    if not brand_id or len(name) > MAX_BRAND_LENGTH:
        return replies.BRAND_USAGE
    # A brand is dropped from the front of item phrases, so it can't also be what an item is called.
    item = _find_item(name, store.list_items())
    if item is not None:
        return replies.brand_is_an_item(name, item)
    if brand_id in {matcher.plain(brand) for brand in known}:
        return replies.brand_already(name)
    store.save_brand(brand_id, name, call.sender.name)
    return replies.brand_saved(name)


def _forget(call) -> str:
    """/forget <alias|brand|unit|store> <name>: take back something that was taught. Entries are never removed."""
    kind, _, name = " ".join(call.args.split()).partition(" ")
    forget = {
        "alias": _forget_alias,
        "brand": _forget_brand,
        "unit": _forget_unit,
        "store": _forget_store,
    }
    if kind.lower() not in forget or not name:
        return replies.FORGET_USAGE
    return forget[kind.lower()](name)


def _forget_alias(name) -> str:
    alias = matcher.normalise(name)
    items = store.list_items()
    holders = [item for item in items if _forget_spellings(item, alias)]
    if holders:
        return replies.forgot_alias(alias, holders)
    named = next(
        (item for item in items if alias and matcher.normalise(item["name"]) == alias),
        None,
    )
    return replies.alias_is_the_name(named) if named else replies.alias_not_known(name)


def _forget_brand(name) -> str:
    """Forget a brand everywhere: as taught with /brand, and on the entries it was noted on.

    The matcher also knows a brand from the entries that carry it, so leaving it
    there would bring it straight back.
    """
    wanted = matcher.plain(name)
    taught = wanted in {matcher.plain(brand) for brand in store.list_brands()}
    if taught:
        store.delete_brand(wanted)
    entries, names = 0, []
    for item in store.list_items():
        if wanted not in {matcher.plain(brand) for brand in item.get("brands", [])}:
            continue
        for event in store.list_events(item["item_id"]):
            if matcher.plain(event.brand or "") == wanted:
                event.brand = None
                store.put_event(item["item_id"], event)
                entries += 1
        apply.refresh_item(item)
        names.append(item["name"])
    if not taught and not entries:
        return replies.brand_not_known(name)
    return replies.forgot_brand(name, entries, names)


def _forget_unit(name) -> str:
    word = name.lower()
    meant = store.list_units().get(word)
    if meant is None:
        if word in quantity.UNIT_WORDS:
            return replies.built_in(word)
        return replies.unit_not_known(word)
    store.delete_unit(word)
    return replies.forgot_unit(word, meant)


def _forget_store(name) -> str:
    """Forget a store saved by "@", so "from <store>" is no longer read as one. Entries keep the store they name."""
    wanted = stores.squash(name)
    for saved in store.list_stores():
        spellings = (saved["name"], *saved.get("aliases", []))
        if wanted in {stores.squash(spelling) for spelling in spellings}:
            store.delete_store(saved["store_id"])
            return replies.forgot_store(saved["name"])
    built_in = stores.store_names().get(wanted)
    return replies.built_in(built_in) if built_in else replies.store_not_known(name)


# --- Helpers ----------------------------------------------------------------------------


def _find_item(target, items, close=False):
    """The item a person means by its ID, its name or one of its aliases.

    With close, a near spelling counts too: good enough for looking, not for changing things.
    """
    wanted = target.strip().lower()
    for item in items:
        if item["item_id"] == wanted:
            return item
    found = matcher.match(target, items)
    if found and (close or found[1] == "exact"):
        return next(item for item in items if item["item_id"] == found[0])
    return None


def _forget_spellings(item, alias) -> bool:
    """Take every stored spelling of an alias off an item, in the table and on the item given. False if it had none."""
    spellings = matcher.spellings_of(alias, item["aliases"])
    for spelling in spellings:
        store.remove_alias(item["item_id"], spelling)
    item["aliases"] = [known for known in item["aliases"] if known not in spellings]
    return bool(spellings)


COMMANDS = {
    "/ping": _ping,
    "/help": _help,
    "/start": _help,
    "/items": _items,
    "/listitems": _list_items,
    "/list": _list,
    "/price": _price,
    "/use": _use,
    "/undo": _undo,
    "/alias": _alias,
    "/rename": _rename,
    "/set": _set,
    "/unit": _unit,
    "/brand": _brand,
    "/listbrands": _list_brands,
    "/forget": _forget,
    "/stats": _stats,
}
