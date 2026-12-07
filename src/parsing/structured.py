"""Parse the message format (PLAN.md §5.1). Pure: no I/O, no AI.

One entry per line: a keyword, then the item words, one quantity, a price and a
store in any order, except that the store goes last. A date ("on 15/09/2026")
can go anywhere. Quantities (quantity.py), dates and expiries (dates.py) and
stores (stores.py) are read by their own modules.
"""

import re
from dataclasses import dataclass

from common.actions import Action
from common.datatypes import Entry
from common.problems import Problem
from parsing import currency, dates, quantity
from parsing.stores import split_store, store_names

# A symbol may touch the item ("+rice"). A word must stand alone ("buy rice", not "buyer").
SYMBOLS = {"+": Action.BOUGHT, "-": Action.FINISHED, "?": Action.PRICE_CHECK}
WORDS = {
    "bought": Action.BOUGHT,
    "buy": Action.BOUGHT,
    "add": Action.BOUGHT,
    "done": Action.FINISHED,
    "finished": Action.FINISHED,
    "out": Action.FINISHED,
    "low": Action.OPENED_LAST,
    "last": Action.OPENED_LAST,
    "have": Action.STOCK_COUNT,
    "price": Action.PRICE_CHECK,
}
# "/bought" is a purchase used on purpose, so it needs its price: "/add" is the one for adding without one.
BOUGHT_WITH_PRICE = "bought_with_price"

# The same entries written as bot commands: "/add rice 5kg" is "+ rice 5kg", "/used rice" is
# "- rice", and "/stocktake rice 2" is "have rice 2".
# "/used" is always "used": with no amount, one pack (the user, 3 Nov 2026). Running out is "-", "finished" or "out".
COMMANDS = {
    "/add": Action.BOUGHT,
    "/bought": BOUGHT_WITH_PRICE,
    "/used": Action.USED,
    "/stocktake": Action.STOCK_COUNT,
}

# This action takes no quantity or price: everything after the keyword is the item.
NO_QUANTITY = (Action.OPENED_LAST,)

_READABLE = re.compile(r"[^\W_]")  # a letter or a digit
_LETTER = re.compile(r"[^\W\d_]")
# A description in brackets, on a line in the format: "have body wash 1x400ml (pink) exp 09/2028".
# A bracket with a number in it is more likely a price ("(U.P. $6.40)"), so it isn't one.
_DESCRIPTION = re.compile(r"\(([^()\d]{1,40})\)")


@dataclass(frozen=True)
class _Price:
    """The line's price: total_price in currency, and the base-currency price written beside a foreign one."""

    total_price: float
    currency: str
    total_price_home: float | None = None


def parse(text, stores=(), units=None) -> list:
    """Return (line, result) for each non-blank line of a message. See parse_line for result."""
    return [
        (line.strip(), parse_line(line, stores, units))
        for line in text.splitlines()
        if line.strip()
    ]


def parse_line(line, stores=(), units=None) -> Entry | Problem | None:
    """Read one line of a message.

    stores are the saved STORE records and units the taught unit words
    ({word: unit word}). Returns the Entry; None for a line that doesn't start
    with a keyword (ordinary chat); or the Problem with a line that does:
    UNREADABLE, BAD_DATE for a date that isn't in the format, BAD_EXPIRY for an
    expiry word with no date it can read, NO_PRICE for /bought without its
    price, UNTRACKED_CURRENCY for a price in a currency that isn't tracked.

    total_price is in `currency`. A foreign price written with its price in the base
    currency beside it ("RM18 ($5.70)") also has that as total_price_home (PLAN.md §8.5).
    """
    raw = " ".join(line.split())
    action, rest = _keyword(raw)
    # A keyword with nothing after it ("done", "??") is ordinary chat, not an attempt.
    if action is None or not _READABLE.search(rest):
        return None
    try:
        return _read_entry(action, rest, raw, stores, units or {})
    except _LineProblem as found:
        return found.problem


class _LineProblem(Exception):
    """Raised while reading a line that can't be recorded: parse_line returns its Problem."""

    def __init__(self, problem):
        super().__init__(problem.value)
        self.problem = problem


def _require(condition, problem):
    if not condition:
        raise _LineProblem(problem)


def _read_entry(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    action, rest, raw, stores, units
) -> Entry:
    """The entry on a line that starts with a keyword. Raises _LineProblem."""
    # "RM 18", "25.80 yuan": one word each, so a store after them is seen.
    rest, expiry = dates.split_expiry(currency.join_markers(rest))
    _require(expiry is not Problem.BAD_EXPIRY, Problem.BAD_EXPIRY)
    rest, description = _split_description(rest)
    rest, on = dates.split_date(rest)
    _require(on is not Problem.BAD_DATE, Problem.BAD_DATE)
    rest, store, store_is_new = split_store(rest, store_names(stores))
    said = {"raw": raw, "explicit": is_explicit(raw), "on": on, "expiry": expiry}
    if action in NO_QUANTITY:
        phrase = " ".join(rest.split())
        _require(_READABLE.search(phrase), Problem.UNREADABLE)
        return Entry(action, phrase, **said)
    _require(not currency.untracked_in(rest), Problem.UNTRACKED_CURRENCY)
    parts = quantity.read_parts(rest, units)
    _require(parts is not None, Problem.UNREADABLE)
    phrase = " ".join(parts.words)
    price = _price(parts.prices)
    _require(
        price is not Problem.UNREADABLE and _READABLE.search(phrase),
        Problem.UNREADABLE,
    )
    found = parts.quantities[0] if parts.quantities else None
    if action in (Action.USED, Action.FINISHED):
        # "- rice" has run out, but "- rice 2" is two packs used, with the rest still there.
        # "/used hand wash" is one bottle used, not the end of it: ledger/apply.py works out which bottle.
        ran_out = action == Action.FINISHED and found is None
        return Entry(
            Action.FINISHED if ran_out else Action.USED, phrase, quantity=found, **said
        )
    # A price check needs both, or there is no unit price to compare.
    _require(
        action != Action.PRICE_CHECK or (price is not None and found is not None),
        Problem.UNREADABLE,
    )
    if action == BOUGHT_WITH_PRICE:
        _require(price is not None, Problem.NO_PRICE)
        action = Action.BOUGHT
    return Entry(
        action,
        phrase,
        quantity=found,
        total_price=price.total_price if price else None,
        currency=price.currency if price else None,
        total_price_home=price.total_price_home if price else None,
        store=store,
        store_is_new=store_is_new,
        description=description,
        **said,
    )


def parse_bought(line, stores=(), units=None):
    """Read a line that has no keyword as if it were a purchase ("facial masks 5 pcs 1.86 from taobao")."""
    entry = parse_line("+ " + line, stores, units)
    if isinstance(entry, Entry):
        entry.raw = " ".join(line.split())
        entry.explicit = False  # nobody typed the "+"
    return entry


def has_keyword(line) -> bool:
    return _keyword(" ".join(line.split()))[0] is not None


def is_explicit(line) -> bool:
    """Whether a line opens with "+", "-", "?" or an entry command: the format used on purpose, not chat."""
    return line.strip()[:1] in SYMBOLS or is_entry_command(line)


def is_entry_command(text) -> bool:
    """Whether a message starts with /add, /bought, /used or /stocktake (with or without "@BotName")."""
    return _command(text.strip().partition(" ")[0]) in COMMANDS


def has_words(line) -> bool:
    """Whether a line has words after its keyword, not only numbers and prices ("+ rice 2 3", not "+ 2 3")."""
    return bool(_LETTER.search(_keyword(" ".join(line.split()))[1]))


def _split_description(text):
    """Take a description in brackets off a line: (the rest, the description or None)."""
    found = _DESCRIPTION.search(text)
    if not found or not found[1].strip():
        return text, None
    rest = " ".join((text[: found.start()] + " " + text[found.end() :]).split())
    return rest, " ".join(found[1].split())


def _price(prices) -> _Price | Problem | None:
    """The line's price, from what quantity.read_parts found, or None, or Problem.UNREADABLE.

    One price is the price, in whichever currency. Two are a foreign price and
    what it cost in the base currency: "RM18 ($5.70)", or "RM18 5.70", since a
    bare number with two decimals is a base-currency price here as everywhere.
    """
    if not prices:
        return None
    if len(prices) == 1:
        return _Price(prices[0].amount, prices[0].currency)
    home = currency.home()
    foreign = [price for price in prices if price.currency != home]
    based = [price for price in prices if price.currency == home]
    if len(prices) == 2 and len(foreign) == 1 and len(based) == 1:
        return _Price(foreign[0].amount, foreign[0].currency, based[0].amount)
    return Problem.UNREADABLE


def _keyword(line):
    """Return (action, rest of the line), or (None, "") if the line doesn't start with a keyword."""
    if line[:1] in SYMBOLS:
        return SYMBOLS[line[0]], line[1:]
    word, _, rest = line.partition(" ")
    action = COMMANDS.get(_command(word)) or WORDS.get(word.lower())
    return (action, rest) if action else (None, "")


def _command(word) -> str:
    """ "/Add@BotName" -> "/add"."""
    return word.split("@")[0].lower()
