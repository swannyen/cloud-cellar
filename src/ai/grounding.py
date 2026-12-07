"""Keep only what the message says (PLAN.md §5.6): the AI is never trusted with facts that are written.

Stores, prices, quantities, dates and expiries are read by code. Anything the
fallback returns that isn't in the text is dropped and named in the entry's
"missed", so the reply can say so.
"""

import re
from collections import Counter
from typing import NamedTuple

from common.actions import PRICED_ACTIONS, STOCKED_ACTIONS, Action
from common.datatypes import Entry, Expiry
from parsing import currency, dates, matcher, quantity, stores

# A price next to one of these is one total for everything in the message ("$31.40 total").
_TOTAL_WORDS = re.compile(
    r"\b(?:total|altogether|all together|in all|for everything|for both|for the lot|combined)\b|一共|总共"
)
# A number, a word, or the end of a clause.
_TOTAL_TOKEN = re.compile(r"\$?\d+(?:\.\d+)?|[^\W\d_]+|[,;:()]|\.(?!\d)")
TOTAL_REACH = 4  # how many words may lie between the price and the word

# What the model copied for an event, and how much each tells one line of a stocktake from another.
# The expiry tells the most: lines often share a quantity and a brand, seldom a date.
_LINE_CLUES = (
    ("expiry_text", 2),
    ("quantity_text", 1),
    ("brand", 1),
    ("description", 1),
)


class Found(NamedTuple):
    """A value read from the message, or None, and what the model gave that isn't there."""

    value: object
    missed: tuple = ()


class FoundStore(NamedTuple):
    """The store for an event, whether it is new, and what the model gave that isn't there."""

    name: str | None
    is_new: bool
    missed: tuple = ()


class FoundPrice(NamedTuple):
    """An event's price, the currency written on it, and what the model gave that isn't there."""

    price: float | None
    paid_in: str | None
    untracked: str | None = None  # a currency the bot doesn't track, so no price
    missed: tuple = ()


NO_PRICE = FoundPrice(None, None)


def ground_free_text(events, text, saved_stores=(), units=None, brands=()) -> list:
    """Turn the fallback's events into entries for the ledger, keeping only what is in the message.

    text is the free text the events were read from; saved_stores and units are
    as for structured.parse_line, and brands every brand the bot knows (see
    matcher.known_brands). The store and the date come from code where code can
    read them, and the date applies to the whole text. A total for several
    items (see shared_totals) is dropped. The quantity words are read by the
    format's own rules. A price's currency is the one written on it (see
    _Message.currency_of), and a price in a currency that isn't tracked is
    dropped, with the currency in the entry's untracked_currency.
    """
    message = _Message(events, text, saved_stores)
    entries = (_ground(event, message, units, brands) for event in events)
    return [entry for entry in entries if entry is not None]


def shared_totals(events, text) -> list:
    """The prices in a message that are one total for several items ("eggs, milk and rice. $31.40 total").

    events are what the model returned for the text. Nobody can say what each
    item cost, so no entry keeps such a price. With one purchase in the
    message, a total is just that purchase's price: [].
    """
    if sum(event.action in PRICED_ACTIONS for event in events) < 2:
        return []
    totals = []
    for line in text.lower().splitlines():
        for word in _TOTAL_WORDS.finditer(line):
            after = _nearest_number(_TOTAL_TOKEN.findall(line[word.end() :]))
            before = _nearest_number(
                reversed(_TOTAL_TOKEN.findall(line[: word.start()]))
            )
            # "eggs $5, total $17": the word goes with one number. That is the one in its own
            # clause, then the nearest, then the one written as a price, then the one after it.
            numbers = [found for found in (after, before) if found]
            if numbers:
                number = min(numbers, key=lambda found: found[:3])[3]
                amount = round(float(number.lstrip("$")), 2)
                if amount not in totals:
                    totals.append(amount)
    return totals


class _Message:
    """What is written in the message, read by code: what the model's events are checked against."""

    def __init__(self, events, text, saved_stores):
        self.text = text
        self.saved_stores = saved_stores
        self.stores_read = list(
            dict.fromkeys(
                found
                for line in text.splitlines()
                if (found := stores.find_store(line, saved_stores))[0]
            )
        )
        # A price counts once for each time it is written: one total put on three items backs none of them.
        # An expiry isn't the day something was bought ("expires on 31/12/2026"), so it is taken out first.
        without_date, self.on = dates.split_date(dates.strip_expiries(text))
        money = currency.money_in(without_date)
        self.written = Counter(round(amount, 2) for amount, _ in money)
        # Each amount -> the currencies it is written in, None for no marker.
        self.marks = {}
        for amount, code in money:
            self.marks.setdefault(round(amount, 2), set()).add(code)
        # An SGD value only uses up a written price beside a foreign one; next to an SGD price it is a repeat.
        home = currency.home()
        self.used = Counter(
            round(event.total_price, 2)
            for event in events
            if event.total_price is not None
        )
        self.used.update(
            round(event.total_price_home, 2)
            for event in events
            if event.total_price_home is not None and event.currency not in (None, home)
        )
        self.shared = shared_totals(events, text)

    def backs(self, amount) -> bool:
        """Whether an amount is written in the message at least as often as the model used it."""
        key = round(amount, 2)
        return 0 < self.used[key] <= self.written[key]

    def price(self, event) -> FoundPrice:
        """The price the model gave for an event, if the message backs it, and the currency written on it."""
        price = event.total_price
        if price is None:
            return NO_PRICE
        if round(price, 2) in self.shared:
            # Not "missed": the reply says once that the total covers several items.
            return NO_PRICE
        if not self.backs(price):
            return FoundPrice(None, None, missed=("price",))
        paid_in = self.currency_of(price, event.currency)
        if paid_in is None:
            return FoundPrice(None, None, missed=("price",))
        if not currency.is_tracked(paid_in):
            return FoundPrice(None, None, untracked=paid_in)
        return FoundPrice(price, paid_in)

    def currency_of(self, amount, named):
        """The currency a price the model gave is written in, or None if that can't be told from the message.

        The marker on the amount decides, not the model. An amount with no
        marker is in the base currency, so a model that names another for it
        has worked that out, and the price isn't used. Only when one amount is
        written in two currencies does the model's pick count.
        """
        found = self.marks.get(round(amount, 2), set())
        home = currency.home()
        if named is not None and named in found:
            return named
        if None in found and named in (None, home):
            return home
        marked = found - {None}
        if len(marked) == 1 and None not in found:
            return marked.pop()  # "RM18" that the model called SGD: the marker is right
        return None

    def home_price(self, amount, price: FoundPrice) -> Found:
        """The base-currency price written beside a foreign one, or None.

        Only next to a foreign price, and only if it is written in the message in the
        base currency (with "$", "S$" or "SGD", or with no marker). Without it, the
        entry is converted at the day's rate instead, so a dropped one is only noted.
        """
        home = currency.home()
        if amount is None or price.price is None or price.paid_in == home:
            return Found(None)
        if self.backs(amount) and self.marks.get(round(amount, 2), set()) & {
            home,
            None,
        }:
            return Found(amount)
        return Found(None, (f"{home} price",))

    def store(self, named) -> FoundStore:
        """The store for an event. named is what the model returned."""
        if len(self.stores_read) == 1:
            # Code read exactly one store in the message, so that is the one.
            return FoundStore(*self.stores_read[0])
        if not named:
            return FoundStore(None, False)
        names = stores.store_names(self.saved_stores)
        known = names.get(stores.squash(named))
        if self.stores_read:
            # Several stores are written: the model may pick between them, nothing else.
            for name, is_new in self.stores_read:
                if name == known or stores.squash(name) == stores.squash(named):
                    return FoundStore(name, is_new)
        else:
            written = _phrases(self.text)
            if stores.squash(named) in written:
                return FoundStore(known or stores.title_store(named), False)
            if known and any(
                spelling in written for spelling, name in names.items() if name == known
            ):
                return FoundStore(known, False)
        return FoundStore(None, False, ("store",))


def _ground(event, message, units, brands):
    """The entry for one of the model's events, or None if there is nothing to record."""
    text = message.text
    store = message.store(event.store)
    price = message.price(event)
    home = message.home_price(event.total_price_home, price)
    found = _grounded_quantity(event.quantity_text, text, units)
    if event.action == Action.PRICE_CHECK and price.price is None:
        return (
            None  # a price check without a price has nothing to add to the price book
        )
    if event.action == Action.USED and found.value is None:
        return None  # nothing to take off the stock
    written = event.brand and _squeeze(event.brand) in _squeeze(text)
    line = _event_line(event, text)
    brand = (event.brand if written else None) or _brand_on(line, brands)
    expiry, description = Found(None), None
    # What is at home: the rest has no pack to tell apart.
    if event.action in STOCKED_ACTIONS:
        expiry = _grounded_expiry(event, text, line)
        description = _grounded_description(event, text, line, brand)
    return Entry(
        action=event.action,
        item_id=event.item_id,
        phrase=event.item_name,
        base_unit=event.base_unit,
        quantity=found.value,
        total_price=price.price,
        currency=price.paid_in,
        total_price_home=home.value,
        untracked_currency=price.untracked,
        store=store.name,
        store_is_new=store.is_new,
        on=message.on,
        expiry=expiry.value,
        description=description,
        brand=brand,
        adds=event.adds,
        missed=store.missed + price.missed + home.missed + found.missed + expiry.missed,
        raw=text,
        free_text=True,
    )


def _grounded_quantity(quantity_text, text, units) -> Found:
    """The quantity the model copied, read by the format's rules, or None."""
    if not quantity_text:
        return Found(None)
    found = None
    if _quoted_from(quantity_text, text):
        found = quantity.read_quantity(quantity_text, units)
    return Found(found, () if found is not None else ("quantity",))


def _nearest_number(tokens):
    """(whether punctuation lies between, words in between, not written as a price, the number), or None."""
    words, punctuated = 0, False
    for token in tokens:
        if token[-1].isdigit():
            return punctuated, words, not (token.startswith("$") or "." in token), token
        if not token[0].isalpha():
            punctuated = True
        elif words == TOTAL_REACH:
            return None
        else:
            words += 1
    return None


def _event_line(event, text):
    """The line of the message an event was read from, or None if that can't be told.

    That is the message itself, or in a message of several lines the one with
    the most of what the model copied for the event. The model sometimes copies
    a word from a neighbouring line ("each"), so no single clue decides. Two
    lines that tie could be either.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) == 1:
        return lines[0]
    scores = [
        sum(
            weight
            for key, weight in _LINE_CLUES
            if getattr(event, key) and _quoted_from(getattr(event, key), line)
        )
        for line in lines
    ]
    best = max(scores, default=0)
    return lines[scores.index(best)] if best and scores.count(best) == 1 else None


def _grounded_expiry(event, text, line) -> Found:
    """The expiry for an event, as dates.split_expiry reads it, or None.

    Code reads it off the event's own line. The model's copy is used only when
    code can't place one, and only if it is written in the message.
    """
    on_line = dates.split_expiry(line)[1] if line else None
    if isinstance(on_line, Expiry):
        return Found(on_line)
    written = event.expiry_text
    if not written:
        return Found(None)
    expiry = dates.read_expiry(written) if _quoted_from(written, text) else None
    if not isinstance(expiry, Expiry):
        return Found(None, ("expiry",))
    return Found(expiry)


def _grounded_description(event, text, line, brand):
    """The model's description of a pack ("pink"), kept only if it is written on the event's own line.

    Without a line to go by, it has to be in the message. It is dropped if it is
    only the brand, and dropped quietly: it is a help in telling packs apart, not a fact anything is counted by.
    """
    description = event.description
    if not description or not _quoted_from(description, line or text):
        return None
    if brand and _squeeze(description) == _squeeze(brand):
        return None
    return description


def _brand_on(line, brands):
    """A known brand written on the event's line, for when the model named none. Two could be either, so neither."""
    if line is None:
        return None
    words = f" {matcher.plain(line)} "
    found = {}
    for brand in brands:
        key = matcher.plain(brand)
        # Chinese and Japanese aren't written with spaces between words.
        if key and (f" {key} " in words or (not key.isascii() and key in words)):
            found.setdefault(key, brand)
    return next(iter(found.values())) if len(found) == 1 else None


def _phrases(text) -> set:
    """Every run of one to three words in the text, squashed, for finding a store name written in it."""
    words = re.sub(r"[\W_]+", " ", text.lower()).split()
    return {
        "".join(words[start : start + length])
        for length in (1, 2, 3)
        for start in range(len(words))
    }


def _squeeze(text) -> str:
    return " ".join(text.lower().split())


def _quoted_from(quoted, text) -> bool:
    """Whether every word of a quotation is in the text, in the same order.

    The model tends to skip the words between a pack count and a pack size
    ("2 packs, 6 rolls per pack"), so gaps are allowed; words that aren't in the
    message are not.
    """
    remaining = iter(_bare_words(text))
    return all(word in remaining for word in _bare_words(quoted))


def _bare_words(text) -> list:
    words = (word.strip(".,;:!?()\"'") for word in text.lower().split())
    return [word for word in words if word]
