"""Tracked items: finding one by ID, making a new one, and the other names (aliases) it learns.

Items are plain dicts as store.py returns them: item_id, name, base_unit and
aliases, plus the state cached on them (see apply.CACHED_FIELDS).
"""

import re

from common.limits import MAX_ALIAS_LENGTH, MAX_ALIASES, MAX_SLUG
from parsing import matcher
from storage import store


def by_id(items, item_id):
    """The item with this ID, or None."""
    return next((item for item in items if item["item_id"] == item_id), None)


def new_item_name(phrase) -> str:
    """The name an item made from a sender's phrase gets: "HAND masks" -> "Hand masks"."""
    return " ".join(phrase.split()).capitalize()


def slugify(name) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:MAX_SLUG].strip("-") or "item"


def create_item(name, base_unit, items, at, phrase=None) -> dict:
    """Write a new item and add it to items, with the sender's phrase as its first alias when that differs from the name.

    Its ID is the name as a slug, numbered if that is taken ("rice-2").
    """
    item = {"name": name, "aliases": [], "base_unit": base_unit, "created_at": at}
    if phrase:
        learn_alias(item, phrase)
    base = slugify(name)
    taken = {known["item_id"] for known in items}
    number = 1
    while True:
        suffix = "" if number == 1 else f"-{number}"
        item["item_id"] = base[: MAX_SLUG - len(suffix)] + suffix
        if item["item_id"] not in taken and store.create_item(item):
            break
        number += 1
    items.append(item)
    return item


def learn_alias(item, phrase) -> bool:
    """Add the phrase to an item that isn't stored yet, so next time it matches without AI.

    False if it wasn't added (see _alias_for).
    """
    alias = _alias_for(item, phrase)
    if alias is None:
        return False
    item["aliases"].append(alias)
    return True


def teach_alias(item, phrase) -> bool:
    """Add the phrase to a stored item's aliases, and to the item as given.

    The alias is appended in one update, so aliases taught at the same moment
    are all kept. False if it wasn't added.
    """
    alias = _alias_for(item, phrase)
    if alias is None or not store.add_alias(item["item_id"], alias, MAX_ALIASES):
        return False
    item["aliases"].append(alias)
    return True


def _alias_for(item, phrase):
    """The phrase as an alias for the item, or None if it is already a name of it, too long, or the list is full."""
    alias = matcher.normalise(phrase)
    if (
        not alias
        or alias in matcher.names(item)
        or len(alias) > MAX_ALIAS_LENGTH
        or len(item["aliases"]) >= MAX_ALIASES
    ):
        return None
    return alias
