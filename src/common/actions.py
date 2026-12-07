"""What can happen to an item. A StrEnum, so stored events (plain strings) compare equal."""

from enum import StrEnum


class Action(StrEnum):
    """What an entry says happened to an item. Stored on every event."""

    BOUGHT = "bought"
    USED = "used"
    STOCK_COUNT = "stock_count"
    OPENED_LAST = "opened_last"
    FINISHED = "finished"
    STILL_HAVE = "still_have"
    PRICE_CHECK = "price_check"


# Entries a price can belong to: paid and seen. A price on any other entry says nothing.
PRICED_ACTIONS = (Action.BOUGHT, Action.PRICE_CHECK)
# What is at home: the entries that keep an expiry date and a description.
STOCKED_ACTIONS = (Action.BOUGHT, Action.STOCK_COUNT)
