"""Quantities (PLAN.md §5.1): reading "2x10", "3kg" or "2 packs of 10 rolls", and working out an item's total.

Numbers are never guessed at: a quantity says what it counts, or resolve_quantity
says why it can't tell, so the caller can ask.
"""

import re
from dataclasses import dataclass

from common.datatypes import ONE_PACK, Amount, Quantity, QuantityKind
from common.limits import MAX_PACKS
from common.numeric import rounded
from common.problems import Problem
from parsing import currency

PACK = "pack"  # what a pack word counts, as opposed to a base unit
# Base units that are counted, not weighed or poured.
COUNT_UNITS = ("piece", "roll", "sheet")

# Unit word -> (base unit, multiplier). A number directly before one is a quantity.
UNIT_WORDS = {
    **dict.fromkeys(
        ("pc", "pcs", "pce", "piece", "pieces", "ea", "nos", "unit", "units"),
        ("piece", 1),
    ),
    **dict.fromkeys(("roll", "rolls", "rl"), ("roll", 1)),
    **dict.fromkeys(("sheet", "sheets", "sht"), ("sheet", 1)),
    **dict.fromkeys(("g", "gm", "gram", "grams"), ("g", 1)),
    **dict.fromkeys(("kg", "kgs"), ("g", 1000)),
    "ml": ("ml", 1),
    **dict.fromkeys(("l", "ltr", "litre", "litres", "liter", "liters"), ("ml", 1000)),
    **dict.fromkeys(
        (
            "pkt",
            "pkts",
            "pack",
            "packs",
            "packet",
            "packets",
            "box",
            "boxes",
            "bottle",
            "bottles",
            "btl",
            "can",
            "cans",
            "tin",
            "tins",
            "bag",
            "bags",
            "tube",
            "tubes",
            "jar",
            "jars",
            "carton",
            "cartons",
            "tub",
            "tubs",
        ),
        (PACK, 1),
    ),
}

NUMBER = r"\d+(?:\.\d+)?"
# "2 x 10", "2×10", "2*10"
_TIMES = re.compile(r"(\d)\s*[x×*]\s*(?=\d)", re.IGNORECASE)
# "500ml x2"
_SIZE_TIMES = re.compile(
    rf"({NUMBER}[^\W\d_]+)\s*[x×*]\s*(\d+)(?![\w.])", re.IGNORECASE
)
_PACKS_SIZE = re.compile(rf"({NUMBER})x({NUMBER})([^\W\d_]+)?", re.IGNORECASE)
_NUMBER_WORD = re.compile(rf"({NUMBER})([^\W\d_]+)")
_BARE = re.compile(NUMBER)
_TWO_DECIMALS = re.compile(r"\d+\.\d\d")
_EACH = ("each", "per", "ea")  # "2 packs ... 10 rolls each", in free text


@dataclass(frozen=True)
class WrittenPrice:
    """A price as written on a line: the amount and the currency of its marker."""

    amount: float
    currency: str


@dataclass(frozen=True)
class LineParts:
    """The words of a line, sorted: prices, quantities and the item's words, in order."""

    prices: list
    quantities: list
    words: list


def read_quantity(text, units=None):
    """The one quantity in a piece of free text ("35 sticks", "pack of 10 rolls"), or None.

    Reads by the same rules as the format, but other words may sit around the
    numbers, and a pack count with a size marked "each" is packs x size. A
    number with no unit or pack word comes back marked bare: in the format
    that means packs, but nobody writing a sentence is thinking of that rule.
    """
    parts = read_parts(text, units or {}, loose=True)
    if parts is None or len(parts.quantities) != 1:
        return None
    return parts.quantities[0]


def resolve_quantity(quantity, base_unit, pack_size) -> Amount | Problem:
    """Work out an entry's total for an item, in the item's base unit.

    Returns an Amount, or Problem.NEED_PACK_SIZE / WRONG_UNIT / UNCLEAR_COUNT
    when the total can't be known without guessing. No quantity means one pack.
    units_per_pack is only set when the quantity was written as packs x size.
    """
    quantity = quantity or ONE_PACK
    if quantity.kind == QuantityKind.PACKS:
        if not pack_size:
            return Problem.NEED_PACK_SIZE
        # "30 eggs" in a sentence: 30 eggs, or 30 packs of them? Rice and shampoo aren't
        # counted singly, so there a number on its own can only be packs.
        if quantity.bare and base_unit in COUNT_UNITS:
            return Problem.UNCLEAR_COUNT
        return Amount(rounded(quantity.packs * pack_size), quantity.packs)
    if not unit_fits(quantity.unit, base_unit):
        return Problem.WRONG_UNIT
    if quantity.kind == QuantityKind.AMOUNT:
        return Amount(quantity.amount)
    return Amount(
        rounded(quantity.packs * quantity.size), quantity.packs, quantity.size
    )


def unit_fits(unit, base_unit) -> bool:
    """Whether a typed unit can count an item. No unit ("2x10") means the item's own."""
    # Household liquids are sold by weight or volume interchangeably; 1 ml is close to 1 g.
    return unit is None or unit == base_unit or {unit, base_unit} == {"g", "ml"}


def unit_word(word, units=None):
    """(base unit or PACK, multiplier) for a built-in or taught unit word, or None."""
    word = word.lower()
    if word in UNIT_WORDS:
        return UNIT_WORDS[word]
    return UNIT_WORDS.get((units or {}).get(word, ""))


def numbers_in(text) -> list:
    """Every number written in a piece of text, as floats."""
    return [float(number) for number in re.findall(NUMBER, text)]


def is_amount(token) -> bool:
    """Whether a word is a price or a quantity, or ends one ("$1.58", "18x7pcs", the "pcs" of "5 pcs")."""
    core = token.strip(",;").rstrip(".")
    return any(character.isdigit() for character in core) or unit_word(core) is not None


def is_price(token) -> bool:
    core = token.strip(",;").rstrip(".")
    return bool(currency.read_price(core) or _TWO_DECIMALS.fullmatch(core))


def read_parts(text, units, loose=False) -> LineParts | None:
    """Sort the words of a line into prices, quantities and item words.

    A bare number with two decimals is a price in the base currency. Returns
    None for more than two prices or more than one quantity, a price inside a
    word, or a number that can't be right (zero, or more packs than MAX_PACKS).
    With loose (free text), a pack count plus a size marked "each" also reads as
    packs x size, a bare number is marked as one, and prices don't matter.
    """
    text = currency.separate_prices(_TIMES.sub(r"\1x", _SIZE_TIMES.sub(r"\2x\1", text)))
    tokens = text.split()
    prices = []
    parts = []  # quantities and words in order, to spot "2 packs of 10 rolls"
    index = 0
    while index < len(tokens):
        try:
            read, used_next = _read_token(tokens, index, units, loose)
        except _Unreadable:
            return None
        if isinstance(read, WrittenPrice):
            prices.append(read)
        elif read is not None:
            parts.append(read)
        index += 2 if used_next else 1
    return _checked(prices, _join_packs_of(parts, units, loose), loose)


class _Unreadable(Exception):
    """A word that makes the whole line unreadable."""


def _read_token(
    tokens, index, units, loose
):  # pylint: disable=too-many-return-statements
    """What tokens[index] is, and whether it took the next word with it.

    A WrittenPrice, a Quantity, the token itself for an item word, or None for a
    word that is neither ("for" before a price). Raises _Unreadable.
    """
    token = tokens[index]
    core = token.strip(",;").rstrip(".")
    after = tokens[index + 1] if index + 1 < len(tokens) else None
    following = unit_word(after.strip(",;."), units) if after is not None else None
    if money := currency.read_price(core):
        return WrittenPrice(rounded(money[0]), money[1]), False
    if match := _PACKS_SIZE.fullmatch(core):
        unit = unit_word(match[3], units) if match[3] else None
        used_next = False
        if match[3] is None and following and following[0] != PACK:
            unit, used_next = following, True  # "2x10 rolls"
        if (match[3] and unit is None) or (unit and unit[0] == PACK):
            raise _Unreadable
        base_unit, multiplier = unit or (None, 1)
        size = rounded(float(match[2]) * multiplier)
        return Quantity.packs_of(rounded(match[1]), size, base_unit), used_next
    if (match := _NUMBER_WORD.fullmatch(core.replace("-", ""))) and unit_word(
        match[2], units
    ):
        # "2pcs", "3kg", "2pkt", "10-roll"
        return _counted(match[1], unit_word(match[2], units)), False
    if _BARE.fullmatch(core) and following:
        return _counted(core, following), True  # "5 pcs", "2 boxes"
    if _TWO_DECIMALS.fullmatch(core):
        return WrittenPrice(rounded(core), currency.home()), False  # "1.86"
    if _BARE.fullmatch(core):
        return Quantity.of_packs(rounded(core), bare=loose), False  # a bare "2"
    if core.lower() == "for" and after is not None and is_price(after):
        return None, False  # "... for $1.96": not an item word
    if currency.has_price(core) and not loose:
        # "(U.P. $6.40)", "$5.70each": a price that isn't a word of its own can't be told apart.
        raise _Unreadable
    return token, False


def _checked(prices, parts, loose) -> LineParts | None:
    """The sorted line, or None if its numbers can't be right."""
    quantities = [part for part in parts if isinstance(part, Quantity)]
    # "2 packs of rice": the "of" after a quantity isn't an item word either.
    words = [
        part
        for position, part in enumerate(parts)
        if isinstance(part, str)
        and not (
            part.lower() == "of"
            and position
            and isinstance(parts[position - 1], Quantity)
        )
    ]
    if (
        len(quantities) > 1
        or any(price.amount == 0 for price in prices)
        or (len(prices) > 2 and not loose)
    ):
        return None
    for quantity in quantities:
        if 0 in (quantity.packs, quantity.size, quantity.amount):
            return None
        if (quantity.packs or 0) > MAX_PACKS:
            return None
    return LineParts(prices, quantities, words)


def _join_packs_of(parts, units, loose):
    """Turn "2 packs of 10 rolls" (a pack count, "of", an amount) into one packs x size quantity."""
    kinds = [part.kind if isinstance(part, Quantity) else None for part in parts]
    of_amount = [
        index
        for index in range(len(parts) - 2)
        if str(parts[index + 1]).lower() == "of"
        and kinds[index + 2] == QuantityKind.AMOUNT
    ]
    for index in of_amount:
        if kinds[index] == QuantityKind.PACKS:
            joined = _from_pair(parts[index], parts[index + 2])
            return parts[:index] + [joined] + parts[index + 3 :]
    if not loose:
        return parts
    words = [part.lower().strip(",;.") for part in parts if isinstance(part, str)]
    quantities = [part for part in parts if isinstance(part, Quantity)]
    found = sorted(quantity.kind for quantity in quantities)
    if found == [QuantityKind.AMOUNT, QuantityKind.PACKS]:
        count = next(q for q in quantities if q.kind == QuantityKind.PACKS)
        amount = next(q for q in quantities if q.kind == QuantityKind.AMOUNT)
        # "2 packs ... 10 rolls each". Without "each" rolls or pieces could be the total ("2 packs 10 rolls"),
        # unless it is one pack. A weight or volume after the count is the size on the label, even with
        # the brand between: "4 bottles 400ml", "2 bottles vete 800ml".
        label = amount.unit in ("g", "ml") and parts.index(amount) > parts.index(count)
        if count.packs == 1 or label or any(word in _EACH for word in words):
            return [_from_pair(count, amount)]
    for index in of_amount:
        named_pack = isinstance(parts[index], str) and unit_word(
            parts[index], units
        ) == (PACK, 1)
        if named_pack and found == [QuantityKind.AMOUNT]:
            # "pack of 10 rolls"
            return [_from_pair(ONE_PACK, parts[index + 2])]
    return parts


def _from_pair(count, amount) -> Quantity:
    return Quantity.packs_of(count.packs, amount.amount, amount.unit)


def _counted(number, unit) -> Quantity:
    """A number with its unit word: an amount in base units, or a count of packs."""
    base_unit, multiplier = unit
    if base_unit == PACK:
        return Quantity.of_packs(rounded(number))
    return Quantity.of_amount(rounded(float(number) * multiplier), base_unit)
