"""Item state computed from the item's event history (pure, no I/O).

Everything is in the item's base unit (pieces, rolls, sheets, g, ml), using each
event's qty. Built so far: stock, status, which brands the stock is, and what to
use next by expiry date. Usage rates, run-out predictions and snoozing
(PLAN.md §8.1) are added in Phase 3.
"""

from dataclasses import dataclass

from common.actions import Action
from common.numeric import rounded
from common.timeutil import sgt_date
from parsing import matcher
from storage import keys


class StockHistory:
    """An item's events, replayed once when it is made.

    Stock, status, the brands and the lots all come from that one pass, so they
    always add up to the same figure, and nothing reads or replays the events again.
    events are oldest first. pack_size is the item's base units per pack, if
    known; base_unit, the item's, says whether a purchase written as "500ml" is one bottle.
    """

    def __init__(self, events, pack_size=None, base_unit=None):
        self.pack_size = pack_size
        self.status = None
        self.last_event_at = None
        self._stock = _Stock(pack_size, base_unit)
        for event in events:
            counted = self._stock.apply(event)
            self.status = _status_after(event, counted, self._stock, self.status)
            self.last_event_at = event.at or self.last_event_at

    @property
    def stock_est(self):
        """What should be at home, or None if nothing has given a figure yet."""
        return self._stock.total()

    def state(self) -> dict:
        """What is cached on the item. A value of None means "not known yet"."""
        return {
            "status": self.status,
            "stock_est": self.stock_est,
            "last_event_at": self.last_event_at,
        }

    def brands_left(self) -> list:
        """What should still be at home, split by brand: [(brand or None, amount)], oldest purchase first.

        This is an estimate. An entry seldom says which pack was used, so the one
        that expires first is taken to go first, then the oldest, unless the entry
        names a brand. Whatever a count finds missing went the same way. The
        amounts add up to stock_est; what has no brand comes last.
        """
        left = {}
        for lot in self._stock.lots:
            left[lot.brand] = rounded(left.get(lot.brand, 0) + lot.amount)
        unbranded = left.pop(None, 0)
        named = [
            (self._stock.spellings[brand], amount) for brand, amount in left.items()
        ]
        return named + ([(None, unbranded)] if unbranded else [])

    def batches_left(self) -> list:
        """What should still be at home, lot by lot, in the order to use it: what expires first, then the oldest.

        A lot is what one purchase or one line of a count brought in. Each comes
        back as {"brand", "description", "amount", "expires_on", "size"}: the brand
        as first written or None, the description written on that line ("pink") or
        None, the amount in base units, the expiry as an ISO date or None, and the
        base units in one pack when that is known. Lots with no expiry come last.
        The amounts add up to stock_est.
        """
        return [
            {
                "brand": self._stock.spellings.get(lot.brand),
                "description": lot.description,
                "amount": lot.amount,
                "expires_on": lot.expires_on,
                "size": lot.size,
            }
            for lot in _use_order(self._stock.lots)
        ]

    def packs_amount(self, packs, brand=None):
        """What the next packs to be used come to, each at its own size: (amount, their size if they are all one), or None.

        "/used hand wash" is one bottle, and it is the bottle to use next (the
        named brand's, then the one that expires first): an Aesop 500 g bottle is
        500 g, whatever the item's usual pack size. Packs beyond what is known to be
        there are the usual pack size. None if a size can't be known.
        """
        pack_size = self.pack_size
        total, left, sizes = 0, packs, set()
        for lot in _use_order(self._stock.lots, matcher.plain(brand or "") or None):
            size = lot.size or pack_size
            if left <= 0:
                break
            if not size:
                return None
            here = min(left, lot.amount / size)
            total, left = total + here * size, rounded(left - here)
            sizes.add(size)
        if left > 0:
            size = pack_size or (next(iter(sizes)) if len(sizes) == 1 else None)
            if not size:
                return None
            total += left * size
            sizes.add(size)
        return rounded(total), (sizes.pop() if len(sizes) == 1 else None)


def event_qty(event, pack_size=None):
    """The event's total in base units, or None if it can't be known.

    Events recorded before quantities were stored have no qty, only the packs
    and pack size they were written with.
    """
    if event.qty is not None:
        return event.qty
    size = event.units_per_pack or pack_size
    if event.packs and size:
        return event.packs * size
    return None


def latest_pack_size(events):
    """(pack size, when) from the newest event written as packs x size, or (None, None)."""
    for event in reversed(events):
        if event.units_per_pack:
            return event.units_per_pack, event.at or ""
    return None, None


def _status_after(event, counted, stock, status):
    """The item's status after an event: "ok", "low", "out", or None when nothing says yet."""
    action = event.action
    if action == Action.BOUGHT:
        return "ok"
    if action == Action.STOCK_COUNT:
        return _level(stock.total(), stock.pack_size) if counted else status
    if action == Action.USED:
        # Only what is known to be there can be counted down.
        if not counted:
            return status
        return "out" if stock.total() == 0 else _level(stock.total(), stock.pack_size)
    if action in (Action.OPENED_LAST, Action.FINISHED):
        # "- aesop hand wash" is about Aesop: with other brands still there, the item isn't out or low.
        if stock.others_left(event):
            return _level(stock.total(), stock.pack_size)
        return "low" if action == Action.OPENED_LAST else "out"
    # still_have and price_check don't change stock (still_have snoozes nudges in Phase 3).
    return status


@dataclass
class _Lot:
    """Some of an item that came in together: one purchase, or one line of a count."""

    brand: str | None  # without capitals or punctuation
    amount: float  # base units still there
    expires_on: str | None = None  # ISO date
    size: float | None = None  # base units in one pack
    # "pink", "green tea fragrance": what tells it from the item's other lots.
    description: str | None = None


class _Stock:
    """What should be at home, as lots (see _Lot), oldest first.

    Counts follow PLAN.md §8.1. The first count of an item on a day replaces
    everything known about it. The counts after it that day carry on the same
    stocktake, so they add up brand by brand: a brand already counted that
    day, in an earlier message, is counted again from scratch, and having no
    brand counts as a brand of its own. The lines of one message always add
    up. A count marked "adds" ("I have another 3 bottles") adds to whatever is there.
    """

    def __init__(self, pack_size, base_unit=None):
        self.pack_size = pack_size
        self.base_unit = base_unit
        self.lots = []
        self.known = False  # no figure until something is bought, counted or runs out
        # brand without capitals or punctuation -> the brand as first written
        self.spellings = {}
        # (day, {brand: the message that last counted it}) for today's counts
        self.stocktake = None

    def total(self):
        return rounded(sum(lot.amount for lot in self.lots)) if self.known else None

    def apply(self, event) -> bool:
        """Take one event into account. True if it gave a figure for the stock."""
        action = event.action
        qty = event_qty(event, self.pack_size)
        brand = _brand_key(event)
        if brand:
            self.spellings.setdefault(brand, event.brand)
        if action == Action.BOUGHT:
            if qty is None:
                return False
            self._add(brand, qty, event)
        elif action == Action.STOCK_COUNT:
            if qty is None:
                return False
            self._count(event, qty, brand)
        elif action == Action.OPENED_LAST:
            if brand and self.others_left(event):
                self._down_to_last_pack(brand)
                return True
            if not self.pack_size:
                return False
            _set_total(self.lots, _Lot(brand, self.pack_size, size=self.pack_size))
        elif action == Action.USED:
            if qty is None or not self.known:
                return False
            _take(self.lots, qty, brand)
            return True
        elif action == Action.FINISHED:
            # A brand that ran out takes only its own packs with it ("- aesop hand wash"); no brand, everything.
            self.lots = [lot for lot in self.lots if brand and lot.brand != brand]
        else:
            return False
        self.known = True
        return True

    def others_left(self, event) -> bool:
        """Whether an entry names a brand and there is stock of other brands too."""
        brand = _brand_key(event)
        return bool(brand) and any(lot.brand != brand for lot in self.lots)

    def _down_to_last_pack(self, brand):
        """Down to the last pack of that brand: what is there of the others stays."""
        mine = sum(lot.amount for lot in self.lots if lot.brand == brand)
        if self.pack_size and mine > self.pack_size:
            _take(self.lots, rounded(mine - self.pack_size), brand)

    def _count(self, event, qty, brand):
        if event.adds:
            self._add(brand, qty, event)
            return
        day, message = _day(event), _message(event)
        counted = (
            self.stocktake[1] if self.stocktake and self.stocktake[0] == day else None
        )
        # A recount with no brand, when nothing branded has been counted that day, starts the stocktake over.
        if counted is None or (
            brand is None and set(counted) == {None} and counted[None] != message
        ):
            if brand:
                self.lots = []
                self._add(brand, qty, event)
            else:
                # Says nothing about brands, so the earlier ones are kept.
                _set_total(self.lots, self._lot(None, qty, event))
            self.stocktake = (day, {brand: message})
            return
        if counted.get(brand, message) != message:
            # Counted again: the new figure replaces it.
            self.lots = [lot for lot in self.lots if lot.brand != brand]
        self._add(brand, qty, event)
        counted[brand] = message

    def _add(self, brand, qty, event):
        if qty:
            self.lots.append(self._lot(brand, qty, event))

    def _lot(self, brand, qty, event):
        size = event.units_per_pack or (qty / event.packs if event.packs else None)
        if not size and event.action == Action.BOUGHT and self.base_unit in ("g", "ml"):
            # "+ hand wash 500ml" is a bottle of 500 ml; a count of "1.6 kg" says nothing about bottles.
            size = qty
        return _Lot(
            brand,
            qty,
            event.expires_on,
            rounded(size) if size else None,
            event.description,
        )


def _brand_key(event):
    """The event's brand without capitals or punctuation, or None."""
    return matcher.plain(event.brand or "") or None


def _level(stock, pack_size) -> str:
    return "ok" if stock > (pack_size or 1) else "low"


def _day(event):
    return sgt_date(event.at) if event.at else None


def _message(event):
    """Which message an event came from (see keys.message_of); without a sort key, its time."""
    return keys.message_of(event.sk) if event.sk else event.at


def _use_order(lots, brand=None) -> list:
    """The lots in the order to use them: the named brand's first, then what expires first, then the oldest."""
    return sorted(
        lots,
        key=lambda lot: (
            not (brand and lot.brand == brand),
            lot.expires_on is None,
            lot.expires_on or "",
        ),
    )


def _take(lots, amount, brand=None):
    """Use up an amount: the named brand's first, then what expires first, then the oldest."""
    for lot in _use_order(lots, brand):
        taken = min(lot.amount, amount)
        lot.amount = rounded(lot.amount - taken)
        amount = rounded(amount - taken)
    lots[:] = [lot for lot in lots if lot.amount > 0]


def _set_total(lots, counted):
    """Make the lots add up to a counted lot's amount. What is missing was used; anything extra is the counted lot."""
    known = sum(lot.amount for lot in lots)
    if counted.amount < known:
        _take(lots, rounded(known - counted.amount))
    elif counted.amount > known:
        counted.amount = rounded(counted.amount - known)
        lots.append(counted)
