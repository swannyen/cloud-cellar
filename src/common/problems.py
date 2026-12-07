"""Why a line isn't recorded.

A plain Enum, not strings: a problem can never be mistaken for a timestamp, a
date or a phrase, which plain strings could be.
"""

from enum import Enum


class Problem(Enum):
    """A reason a line isn't recorded. The bot's reply says it (bot/replies.py)."""

    # --- Reading the format (parsing/) ---
    # Starts with a keyword but can't be read.
    UNREADABLE = "unreadable"
    # A date that isn't in the format, or doesn't exist.
    BAD_DATE = "bad_date"
    # A date still to come: nothing is logged ahead.
    FUTURE_DATE = "future_date"
    # An expiry word with no date it can read, or a date that doesn't exist.
    BAD_EXPIRY = "bad_expiry"
    # /bought without its price.
    NO_PRICE = "no_price"
    # "JPY500": a currency the bot doesn't track.
    UNTRACKED_CURRENCY = "untracked_currency"

    # --- Working out the total (parsing/quantity.py) ---
    # Packs of an item with no pack size.
    NEED_PACK_SIZE = "need_pack_size"
    # "500ml" for something counted in pieces.
    WRONG_UNIT = "wrong_unit"
    # "30 eggs" in a sentence: eggs, or packs?
    UNCLEAR_COUNT = "unclear_count"

    # --- Recording (ledger/apply.py) ---
    # The AI item match failed.
    LOOKUP_FAILED = "lookup_failed"
    # The AI says the phrase isn't a household product.
    NOT_A_PRODUCT = "not_a_product"
    # A count whose quantity couldn't be read.
    COUNT_UNREAD = "count_unread"
