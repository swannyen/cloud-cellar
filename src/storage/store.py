"""DynamoDB reads and writes for the single table (PLAN.md §3).

Callers work with plain values: dicts of ints, floats and strings, and Event
objects for an item's events. The DynamoDB details (Decimal numbers, keys,
dropping empty attributes, update expressions) stay in here. Key formats are in keys.py.

An item is written whole only when it is created. After that each change is an
update of just the attributes it touches, so two messages handled at once can't
undo each other's changes: an alias taught while a purchase is being recorded stays.
"""

import time
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common import settings
from common.datatypes import Event, PendingMatch
from storage import keys

DEDUPE_TTL_SECONDS = 2 * 24 * 60 * 60
UNDO_TTL_SECONDS = 24 * 60 * 60
PENDING_TTL_SECONDS = 7 * 24 * 60 * 60
STAT_NAMES = ("lines_structured", "ai_match_calls", "ai_full_calls", "lines_rejected")
ALIAS_RETRIES = 3  # how often to re-read an item whose aliases changed under us

_CONDITION_FAILED = "ConditionalCheckFailedException"
_EXISTS = "attribute_exists(pk)"

_table = None  # pylint: disable=invalid-name  # the boto3 Table, made once per Lambda container


def _get_table():
    global _table  # pylint: disable=global-statement
    if _table is None:
        name = settings.get().table_name
        if not name:
            raise RuntimeError("TABLE_NAME is not set")
        _table = boto3.resource("dynamodb").Table(name)
    return _table


# --- Dedupe markers ---------------------------------------------------------


def first_delivery(update_id) -> bool:
    """Record the update ID. False means it was already recorded (a Telegram retry)."""
    marker = {"ttl": int(time.time()) + DEDUPE_TTL_SECONDS}
    return _put(keys.update_pk(update_id), keys.NO_SORT_KEY, marker, only_if_new=True)


# --- Items ------------------------------------------------------------------


def list_items() -> list:
    return [_as_item(record) for record in _query(keys.ITEM_PK)]


def get_item(item_id):
    record = _get(keys.ITEM_PK, item_id)
    return _as_item(record) if record else None


def create_item(item) -> bool:
    """Write a new item. False if its ID is already taken."""
    return _put(keys.ITEM_PK, item["item_id"], _without_id(item), only_if_new=True)


def set_item_fields(item_id, changes) -> bool:
    """Change some of an item's attributes and leave the rest. A None value removes the attribute.

    False if the item no longer exists: it is never brought back half-made.
    """
    return _update(keys.ITEM_PK, item_id, set_values=changes)


def add_alias(item_id, alias, limit) -> bool:
    """Append an alias to the item's list, unless it is there already or the list is full.

    Done in one conditional update, so an alias someone else adds at the same
    moment is kept. False if it wasn't added (or the item is gone).
    """
    return _update(
        keys.ITEM_PK,
        item_id,
        expression="SET #a = list_append(if_not_exists(#a, :none), :new)",
        condition=(
            f"{_EXISTS} AND (attribute_not_exists(#a) OR "
            "(NOT contains(#a, :alias) AND size(#a) < :limit))"
        ),
        names={"#a": "aliases"},
        values={":none": [], ":new": [alias], ":alias": alias, ":limit": limit},
    )


def remove_alias(item_id, alias) -> bool:
    """Take one alias, spelled exactly as stored, off the item's list. False if it isn't there.

    The alias is removed by its position, on condition that it is still in that
    position, so a list changed in the meantime is read again rather than cut in the wrong place.
    """
    for _ in range(ALIAS_RETRIES):
        item = get_item(item_id)
        if item is None or alias not in item["aliases"]:
            return False
        index = item["aliases"].index(alias)
        if _update(
            keys.ITEM_PK,
            item_id,
            expression=f"REMOVE #a[{index}]",
            condition=f"#a[{index}] = :alias",
            names={"#a": "aliases"},
            values={":alias": alias},
        ):
            return True
    raise RuntimeError(f"{item_id}: its aliases kept changing while one was removed")


def delete_item(item_id):
    _delete(keys.ITEM_PK, item_id)


# --- Events -----------------------------------------------------------------


def put_event(item_id, event: Event):
    """Write an event under its item. The event's sk says where (see keys.event_sk)."""
    if not event.sk:
        raise ValueError("an event needs its sort key before it is stored")
    _put(keys.event_pk(item_id), event.sk, event.to_record())


def list_events(item_id) -> list:
    """The item's events, oldest first, and the lines of one message in the order they were written."""
    events = [Event.from_record(record) for record in _query(keys.event_pk(item_id))]
    return sorted(events, key=lambda event: keys.event_order(event.sk))


def get_event(pk, sk):
    record = _get(pk, sk)
    return Event.from_record(record) if record else None


def delete_event(pk, sk):
    _delete(pk, sk)


# --- Each user's recent events (for /undo) -------------------------------------


def add_recent_event(user_id, sk, record):
    """Remember an event the user just logged. sk starts with when it was logged, so they sort in that order.

    DynamoDB removes the record some time after 24 hours; callers still check its age.
    """
    ttl = int(time.time()) + UNDO_TTL_SECONDS
    _put(keys.user_pk(user_id), sk, {**record, "ttl": ttl})


def list_recent_events(user_id) -> list:
    """The user's remembered events, oldest first."""
    return _query(keys.user_pk(user_id))


def delete_recent_event(user_id, sk):
    _delete(keys.user_pk(user_id), sk)


# --- Stores first used with "@" --------------------------------------------------


def list_stores() -> list:
    return [{**record, "store_id": record["sk"]} for record in _query(keys.STORE_PK)]


def save_store(store_id, name, at):
    _put(keys.STORE_PK, store_id, {"name": name, "aliases": [], "last_used_at": at})


def delete_store(store_id):
    _delete(keys.STORE_PK, store_id)


# --- Unit words taught with /unit ------------------------------------------------


def list_units() -> dict:
    """Taught unit words: {word: the built-in unit word it means}."""
    return {record["sk"]: record["means"] for record in _query(keys.UNIT_PK)}


def save_unit(word, means, added_by):
    _put(keys.UNIT_PK, word, {"means": means, "added_by": added_by})


def delete_unit(word):
    _delete(keys.UNIT_PK, word)


# --- Brands taught with /brand ----------------------------------------------------


def list_brands() -> list:
    """The names of the taught brands, as they were typed."""
    return [record["name"] for record in _query(keys.BRAND_PK)]


def save_brand(brand_id, name, added_by):
    _put(keys.BRAND_PK, brand_id, {"name": name, "added_by": added_by})


def delete_brand(brand_id):
    _delete(keys.BRAND_PK, brand_id)


# --- Exchange rates (PLAN.md §8.5) -------------------------------------------------
# sk is the Singapore day rates were fetched for ("2026-11-13").


def list_fx() -> list:
    """Every saved exchange-rate record, oldest day first, each with its "sk"."""
    return _query(keys.FX_PK)


def save_fx(sk, record):
    _put(keys.FX_PK, sk, record)


# --- Guessed matches waiting for a button tap -------------------------------------


def put_pending(update_id, line, pending: PendingMatch):
    ttl = int(time.time()) + PENDING_TTL_SECONDS
    _put(
        keys.pending_pk(update_id, line),
        keys.NO_SORT_KEY,
        {**pending.to_record(), "ttl": ttl},
    )


def get_pending(update_id, line):
    record = _get(keys.pending_pk(update_id, line), keys.NO_SORT_KEY)
    return PendingMatch.from_record(record) if record else None


def take_pending(update_id, line):
    """Remove a pending match and return it, or None if it was already gone.

    One conditional delete, so two taps at once can't both act on it.
    """
    try:
        response = _get_table().delete_item(
            Key=_key(keys.pending_pk(update_id, line), keys.NO_SORT_KEY),
            ConditionExpression=_EXISTS,
            ReturnValues="ALL_OLD",
        )
    except ClientError as err:
        if _condition_failed(err):
            return None
        raise
    return PendingMatch.from_record(_from_db(response["Attributes"]))


def delete_pending(update_id, line):
    _delete(keys.pending_pk(update_id, line), keys.NO_SORT_KEY)


# --- Monthly usage counters (for /stats) ----------------------------------------


def add_stats(month, counts):
    """Add to the month's counters. month is "yyyy-mm"; counts maps STAT_NAMES to amounts.

    The update is atomic, so two messages handled at once are both counted.
    """
    counts = {name: amount for name, amount in counts.items() if amount}
    if not counts:
        return
    _get_table().update_item(
        Key=_key(keys.STATS_PK, month),
        UpdateExpression="ADD " + ", ".join(f"#n{i} :v{i}" for i in range(len(counts))),
        ExpressionAttributeNames={f"#n{i}": name for i, name in enumerate(counts)},
        ExpressionAttributeValues={
            f":v{i}": amount for i, amount in enumerate(counts.values())
        },
    )


def get_stats(month) -> dict:
    """The month's counters, with 0 for any that haven't been counted yet."""
    record = _get(keys.STATS_PK, month) or {}
    return {name: record.get(name, 0) for name in STAT_NAMES}


# --- Whole table ------------------------------------------------------------------


def all_records() -> list:
    """Every record in the table, keys included, for scripts/export_csv.py. A full scan, so the bot never calls it."""
    return _paginate(_get_table().scan, ConsistentRead=True)


# --- Table access -------------------------------------------------------------


def _key(pk, sk) -> dict:
    return {"pk": pk, "sk": sk}


def _put(pk, sk, attributes, only_if_new=False) -> bool:
    kwargs = {"Item": _to_db({**attributes, **_key(pk, sk)})}
    if only_if_new:
        kwargs["ConditionExpression"] = "attribute_not_exists(pk)"
    try:
        _get_table().put_item(**kwargs)
    except ClientError as err:
        if only_if_new and _condition_failed(err):
            return False
        raise
    return True


def _update(  # pylint: disable=too-many-arguments
    pk,
    sk,
    *,
    set_values=None,
    expression=None,
    condition=_EXISTS,
    names=None,
    values=None,
) -> bool:
    """One conditional update_item. False if the condition failed.

    With set_values ({attribute: value}), the expression is built: SET for each
    value, REMOVE for each None. Otherwise expression, names and values are used as given.
    """
    names, values = dict(names or {}), dict(values or {})
    if set_values is not None:
        expression = _set_expression(set_values, names, values)
        if expression is None:
            return True  # nothing to change
    kwargs = {
        "Key": _key(pk, sk),
        "UpdateExpression": expression,
        "ConditionExpression": condition,
        "ExpressionAttributeNames": names,
    }
    if values:
        kwargs["ExpressionAttributeValues"] = _to_db(values)
    try:
        _get_table().update_item(**kwargs)
    except ClientError as err:
        if _condition_failed(err):
            return False
        raise
    return True


def _set_expression(changes, names, values):
    """ "SET #f0 = :f0, ... REMOVE #f1, ...", filling in names and values. None if there is nothing to do."""
    sets, removes = [], []
    for index, (attribute, value) in enumerate(changes.items()):
        name = f"#f{index}"
        names[name] = attribute
        if value is None:
            removes.append(name)
        else:
            values[f":f{index}"] = value
            sets.append(f"{name} = :f{index}")
    parts = []
    if sets:
        parts.append("SET " + ", ".join(sets))
    if removes:
        parts.append("REMOVE " + ", ".join(removes))
    return " ".join(parts) or None


def _condition_failed(err: ClientError) -> bool:
    return err.response["Error"]["Code"] == _CONDITION_FAILED


# Reads are strongly consistent: an event is replayed right after it is written.
def _get(pk, sk):
    record = _get_table().get_item(Key=_key(pk, sk), ConsistentRead=True).get("Item")
    return _from_db(record) if record else None


def _query(pk) -> list:
    return _paginate(
        _get_table().query, KeyConditionExpression=Key("pk").eq(pk), ConsistentRead=True
    )


def _paginate(call, **kwargs) -> list:
    """Every page of a query or scan, converted from DynamoDB's types."""
    records = []
    while True:
        page = call(**kwargs)
        records.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return [_from_db(record) for record in records]
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _delete(pk, sk):
    _get_table().delete_item(Key=_key(pk, sk))


def _as_item(record) -> dict:
    item = {key: value for key, value in record.items() if key not in ("pk", "sk")}
    item["item_id"] = record["sk"]
    item.setdefault("aliases", [])
    return item


def _without_id(item) -> dict:
    return {key: value for key, value in item.items() if key != "item_id"}


def _to_db(value):
    """boto3 rejects floats, and unknown (None) attributes are simply left out.

    Enum strings (an Action) are stored as the plain strings they stand for.
    """
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        return str(value)
    if isinstance(value, dict):
        return {key: _to_db(inner) for key, inner in value.items() if inner is not None}
    if isinstance(value, (list, tuple)):
        return [_to_db(inner) for inner in value]
    return value


def _from_db(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _from_db(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [_from_db(inner) for inner in value]
    return value
