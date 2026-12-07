"""The price book: an item's price history and how a new price compares with it (PLAN.md §8.2).

Pure, no I/O. Unit prices are per base unit, in the event's own currency. A
price is only ever judged against earlier prices in its own currency; a foreign
one with a base-currency value is also set against the best base-currency price
(PLAN.md §8.5). The stock-up suggestion needs the usage rate, so it comes with Phase 3b.
"""

import statistics

from common import settings
from common.actions import PRICED_ACTIONS, Action
from common.timeutil import SGT, parse_iso
from parsing import currency

HISTORY_DAYS = 365
NEAR_BEST = 1.03  # this close to the best price still counts as the best
ABOVE_USUAL = 1.15  # this far over the median is above usual
MIN_POINTS_FOR_GOOD = 4  # a quartile of fewer prices says little

FIRST, BEST, GOOD, ABOVE, TYPICAL = "first", "best", "good", "above", "typical"


class PriceBook:
    """An item's prices over the last year, as of `now` (epoch seconds).

    Each currency's points are worked out once, the first time they are asked for.
    """

    def __init__(self, events, now):
        self._priced = [event for event in events if _has_price(event)]
        self._now = now
        self._points = {}

    def points(self, code=None) -> list:
        """The item's prices in one currency (the base currency by default), oldest first.

        Every entry is a true log, and each one counts towards stock. But a price
        says the same thing however many times it is written, so entries on one
        day with the same unit price and store are one point, and "entries" says
        how many. A point is {"unit_price", "unit_price_home", "day", "store",
        "paid", "entries"}, where unit_price_home is the base-currency value (see
        home_value), or None when it isn't known.
        """
        code = code or settings.get().home_currency
        if code not in self._points:
            self._points[code] = self._points_in(code)
        return self._points[code]

    def currencies(self) -> list:
        """The currencies the item has prices in: the base currency first, then the others by code."""
        found = {event_currency(event) for event in self._priced}
        home = settings.get().home_currency
        return ([home] if home in found else []) + sorted(found - {home})

    def home_comparison(self, record):
        """For a foreign price with a base-currency value: {"unit_price_home", "best"}, best being the
        best earlier base-currency point (None if there are none). None for any other price.
        """
        if (
            event_currency(record) == settings.get().home_currency
            or record.unit_price_home is None
        ):
            return None
        points = self.points()
        return {
            "unit_price_home": record.unit_price_home,
            "best": best_point(points) if points else None,
        }

    def cheapest_anywhere(self):
        """The cheapest price in any currency over the last year, by its base-currency value, as
        {"unit_price", "currency", "unit_price_home", "day", "store"}. None if no price has one.
        Of equal prices, the last one listed.
        """
        valued = [
            {**point, "currency": code}
            for code in self.currencies()
            for point in self.points(code)
            if point["unit_price_home"] is not None
        ]
        return min(
            reversed(valued), key=lambda point: point["unit_price_home"], default=None
        )

    def _points_in(self, code) -> list:
        oldest = self._now - HISTORY_DAYS * 24 * 60 * 60
        points = []
        for event in self._priced:
            if event_currency(event) != code:
                continue
            when = parse_iso(event.at)
            if when.timestamp() < oldest:
                continue
            point = {
                "unit_price": event.unit_price,
                "unit_price_home": home_value(event),
                "day": when.astimezone(SGT).date(),
                "store": event.store,
                "paid": event.action == Action.BOUGHT,
                "entries": 1,
            }
            repeat = next(
                (known for known in points if _same_price(known, point)), None
            )
            if repeat is None:
                points.append(point)
            else:
                repeat["entries"] += 1
                repeat["paid"] = repeat["paid"] or point["paid"]
                repeat["store"] = repeat["store"] or point["store"]
        return points


def event_currency(event) -> str:
    """The currency an event's price is in. The purchases logged before events stored one are SGD."""
    return event.currency or currency.LEGACY_CURRENCY


def home_value(event):
    """An event's unit price in the base currency, or None if that isn't known.

    A base-currency price is its own value. A foreign one has the value worked
    out when it was logged, at that day's rate, if a rate was to be had. Either
    only counts if the event was logged under today's base currency.
    """
    home = settings.get().home_currency
    if (event.home_currency or currency.LEGACY_CURRENCY) != home:
        return None
    if event_currency(event) == home:
        return event.unit_price
    return event.unit_price_home


def best_point(points) -> dict:
    """The cheapest point, and the most recent one if the price has been seen more than once."""
    return min(reversed(points), key=lambda point: point["unit_price"])


def usual_price(points) -> float:
    return statistics.median(point["unit_price"] for point in points)


def verdict(price, points) -> dict:
    """How a new unit price compares with the earlier points: {"kind", "price", "best", "usual"}."""
    if not points:
        return {"kind": FIRST, "price": price}
    prices = [point["unit_price"] for point in points]
    best = best_point(points)
    usual = usual_price(points)
    if price <= best["unit_price"] * NEAR_BEST:
        kind = BEST
    elif (
        len(points) >= MIN_POINTS_FOR_GOOD
        and price <= statistics.quantiles(prices, n=4, method="inclusive")[0]
    ):
        kind = GOOD
    elif price >= usual * ABOVE_USUAL:
        kind = ABOVE
    else:
        kind = TYPICAL
    return {"kind": kind, "price": price, "best": best, "usual": usual}


def _has_price(event) -> bool:
    return event.action in PRICED_ACTIONS and bool(event.unit_price)


def _same_price(known, point) -> bool:
    """One day, one price, one store. An entry that names no store could be any of them."""
    stores = known["store"], point["store"]
    return (
        known["day"] == point["day"]
        and known["unit_price"] == point["unit_price"]
        and (not all(stores) or stores[0].lower() == stores[1].lower())
    )
