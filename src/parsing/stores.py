"""Stores on a line: "@fairprice", "from taobao", or a known store written last ("$21.85 taobao")."""

import re

from common.limits import MAX_STORE_LENGTH
from parsing import currency, dates, quantity

# Stores every household starts with: spelling -> name. Capitals, spaces and
# punctuation in a spelling don't matter ("jb watsons" also covers "JBWatsons").
# Stores first used with "@" are saved as STORE records and passed in as `stores`.
STORE_ALIASES = {
    "ntuc": "FairPrice",
    "fairprice": "FairPrice",
    "fp": "FairPrice",
    "ntucfairprice": "FairPrice",
    "ss": "Sheng Siong",
    "shengsiong": "Sheng Siong",
    "cs": "Cold Storage",
    "coldstorage": "Cold Storage",
    "tb": "Taobao",
    "taobao": "Taobao",
    "淘宝": "Taobao",
    "jd": "JD",
    "京东": "JD",
    "jd.com": "JD",
    "lazada": "Lazada",
    "lzd": "Lazada",
    "sp": "Shopee",
    "shopee": "Shopee",
    "jb": "JB",
}
STORE_WORDS = ("from", "at")  # "from taobao", "at ntuc": only before a known store


def store_names(stores=()) -> dict:
    """Every known store spelling (see squash) -> the store's name."""
    names = {squash(spelling): name for spelling, name in STORE_ALIASES.items()}
    for store in stores:
        for spelling in (store["name"], *store.get("aliases", [])):
            names[squash(spelling)] = store["name"]
    return names


def find_store(line, stores=()):
    """The store a line names with "@" or with from/at + a known store: (name, is new), or (None, False)."""
    text = currency.join_markers(" ".join(line.split()))
    without_dates = dates.split_date(dates.split_expiry(text)[0])[0]
    return split_store(without_dates, store_names(stores))[1:]


def split_store(text, names):
    """Take the store off the end of a line. Returns (the rest, store name or None, whether it is new)."""
    if "@" in text:
        rest, _, typed = text.partition("@")
        typed = " ".join(typed.split())[:MAX_STORE_LENGTH].strip()
        if not typed:
            return rest, None, False
        known = names.get(squash(typed))
        return rest, known or title_store(typed), known is None
    words = text.split()
    for index, word in enumerate(words[:-1]):
        # "+ bread at home" stays an item: only a known store counts here.
        known = word.lower() in STORE_WORDS and names.get(
            squash(" ".join(words[index + 1 :]))
        )
        if known:
            return " ".join(words[:index]), known, False
    # "… $21.85 taobao": a known store written last, straight after the price or quantity, is the store too.
    for size in (3, 2, 1):
        known = (
            len(words) > size
            and quantity.is_amount(words[-size - 1])
            and names.get(squash(" ".join(words[-size:])))
        )
        if known:
            return " ".join(words[:-size]), known, False
    return text, None, False


def title_store(typed) -> str:
    """How a store nobody has saved yet is written: "don don donki" -> "Don Don Donki"."""
    return " ".join(word.capitalize() for word in typed.split())


def squash(text) -> str:
    """Lowercase letters and digits only, so "Sheng Siong" and "shengsiong" compare equal."""
    return re.sub(r"[\W_]+", "", text.lower())
