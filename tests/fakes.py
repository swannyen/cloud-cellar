"""Shared test helpers. Importing this module also puts src/ on sys.path."""

import copy
import re
import sys
from pathlib import Path

from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# pylint: disable=wrong-import-position  # these need src/ on sys.path
from common.datatypes import Entry, Event, Sender  # noqa: E402
from parsing import structured  # noqa: E402
from storage import store  # noqa: E402

MEI = Sender(42, "Mei")
_CONDITION_FAILED = "ConditionalCheckFailedException"


class FakeTable:
    """In-memory DynamoDB table covering the calls store.py makes.

    Like boto3 it refuses floats, so a missed Decimal conversion fails the test.
    Update and condition expressions are evaluated for the forms store.py writes
    (see _Expression), and an unknown form fails the test.
    """

    def __init__(self):
        self.rows = {}
        self.fail_with = None  # an error code to raise from every call
        self.page_size = None  # set to exercise query pagination
        self.before_update = (
            None  # called with the Key before each update_item, to simulate a race
        )

    def put_item(self, Item, ConditionExpression=None):
        self._maybe_fail("PutItem")
        _reject_floats(Item)
        key = (Item["pk"], Item["sk"])
        if ConditionExpression is not None:
            assert (
                ConditionExpression == "attribute_not_exists(pk)"
            ), ConditionExpression
            if key in self.rows:
                raise _client_error(_CONDITION_FAILED, "PutItem")
        self.rows[key] = copy.deepcopy(Item)
        return {}

    def get_item(self, Key, ConsistentRead=False):
        self._maybe_fail("GetItem")
        row = self.rows.get((Key["pk"], Key["sk"]))
        return {"Item": copy.deepcopy(row)} if row else {}

    def delete_item(self, Key, ConditionExpression=None, ReturnValues=None):
        self._maybe_fail("DeleteItem")
        key = (Key["pk"], Key["sk"])
        if ConditionExpression is not None:
            if not _Expression(ConditionExpression, {}, {}).holds(self.rows.get(key)):
                raise _client_error(_CONDITION_FAILED, "DeleteItem")
        row = self.rows.pop(key, None)
        if ReturnValues == "ALL_OLD" and row is not None:
            return {"Attributes": row}
        return {}

    def update_item(  # pylint: disable=too-many-arguments
        self,
        Key,
        UpdateExpression,
        ExpressionAttributeNames,
        ExpressionAttributeValues=None,
        ConditionExpression=None,
    ):
        self._maybe_fail("UpdateItem")
        values = ExpressionAttributeValues or {}
        _reject_floats(values)
        if self.before_update:
            self.before_update(Key)
        key = (Key["pk"], Key["sk"])
        if UpdateExpression.startswith("ADD "):
            self._add(key, Key, UpdateExpression, ExpressionAttributeNames, values)
            return {}
        row = self.rows.get(key)
        if ConditionExpression is not None and not _Expression(
            ConditionExpression, ExpressionAttributeNames, values
        ).holds(row):
            raise _client_error(_CONDITION_FAILED, "UpdateItem")
        row = copy.deepcopy(row) if row is not None else dict(Key)
        _apply_update(row, UpdateExpression, ExpressionAttributeNames, values)
        self.rows[key] = row
        return {}

    def _add(self, key, Key, expression, names, values):
        """The counters' form: "ADD #n0 :v0, #n1 :v1"."""
        row = self.rows.setdefault(key, dict(Key))
        for pair in expression[len("ADD ") :].split(", "):
            name, value = pair.split()
            attribute = names[name]
            row[attribute] = row.get(attribute, 0) + values[value]

    def query(
        self, KeyConditionExpression, ConsistentRead=False, ExclusiveStartKey=None
    ):
        self._maybe_fail("Query")
        expression = KeyConditionExpression.get_expression()
        key, value = expression["values"]
        assert expression["operator"] == "=" and key.name == "pk", expression
        rows = sorted(
            (row for (pk, _), row in self.rows.items() if pk == value),
            key=lambda r: r["sk"],
        )
        if ExclusiveStartKey:
            rows = [row for row in rows if row["sk"] > ExclusiveStartKey["sk"]]
        page = rows[: self.page_size] if self.page_size else rows
        result = {"Items": copy.deepcopy(page)}
        if len(page) < len(rows):
            result["LastEvaluatedKey"] = {"pk": value, "sk": page[-1]["sk"]}
        return result

    def scan(self, ConsistentRead=False, ExclusiveStartKey=None):
        self._maybe_fail("Scan")
        rows = [row for _, row in sorted(self.rows.items())]
        if ExclusiveStartKey:
            start = (ExclusiveStartKey["pk"], ExclusiveStartKey["sk"])
            rows = [row for row in rows if (row["pk"], row["sk"]) > start]
        page = rows[: self.page_size] if self.page_size else rows
        result = {"Items": copy.deepcopy(page)}
        if len(page) < len(rows):
            result["LastEvaluatedKey"] = {"pk": page[-1]["pk"], "sk": page[-1]["sk"]}
        return result

    def keys(self, pk_prefix=""):
        return sorted(key for key in self.rows if key[0].startswith(pk_prefix))

    def _maybe_fail(self, operation):
        if self.fail_with:
            raise _client_error(self.fail_with, operation)


# --- Update and condition expressions --------------------------------------------

_MISSING = object()
_TOKEN = re.compile(r"\(|\)|,|<=|>=|<>|=|<|>|[:#]?\w+(?:\[\d+\])?")
_PATH = re.compile(r"(?P<name>[#]?\w+)(?:\[(?P<index>\d+)\])?")


def _apply_update(row, expression, names, values):
    """SET #x = :v | #x = list_append(if_not_exists(#x, :e), :v), and REMOVE #x | #x[n]."""
    clauses = re.split(r"\b(SET|REMOVE)\b", expression)
    removals = []
    for verb, body in zip(clauses[1::2], clauses[2::2]):
        for part in _split_top_level(body):
            if verb == "SET":
                path, value = (side.strip() for side in part.split("=", 1))
                row[_attribute(path, names)] = _set_value(value, row, names, values)
            else:
                removals.append(part.strip())
    # Removing list elements by index: highest first, so earlier indexes stay right.
    for part in sorted(
        removals, key=lambda path: -int(_PATH.fullmatch(path)["index"] or -1)
    ):
        match = _PATH.fullmatch(part)
        attribute = _attribute(match["name"], names)
        if match["index"] is None:
            row.pop(attribute, None)
        elif attribute in row and int(match["index"]) < len(row[attribute]):
            del row[attribute][int(match["index"])]


def _set_value(text, row, names, values):
    append = re.fullmatch(
        r"list_append\(if_not_exists\((\S+), (:\w+)\), (:\w+)\)", text
    )
    if append:
        attribute = _attribute(append[1], names)
        start = row.get(attribute, values[append[2]])
        return copy.deepcopy(list(start) + list(values[append[3]]))
    assert text.startswith(":"), f"unsupported SET value: {text}"
    return copy.deepcopy(values[text])


def _split_top_level(text):
    parts, depth, current = [], 0, ""
    for character in text:
        depth += character == "("
        depth -= character == ")"
        if character == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += character
    return [part for part in [*parts, current] if part.strip()]


def _attribute(path, names):
    return names.get(path, path)


class _Expression:
    """A condition: AND, OR, NOT, brackets, = and <, attribute_exists, attribute_not_exists, contains and size."""

    def __init__(self, text, names, values):
        self.tokens = _TOKEN.findall(text)
        self.names, self.values = names, values
        self.position, self.row = 0, None

    def holds(self, row) -> bool:
        self.position, self.row = 0, row
        result = self._or()
        assert self.position == len(self.tokens), self.tokens[self.position :]
        return bool(result)

    def _peek(self):
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def _take(self, expected=None):
        token = self.tokens[self.position]
        assert expected is None or token == expected, (token, expected)
        self.position += 1
        return token

    def _or(self):
        result = self._and()
        while self._peek() == "OR":
            self._take()
            result = self._and() or result
        return result

    def _and(self):
        result = self._not()
        while self._peek() == "AND":
            self._take()
            result = self._not() and result
        return result

    def _not(self):
        if self._peek() == "NOT":
            self._take()
            return not self._not()
        if self._peek() == "(":
            self._take()
            result = self._or()
            self._take(")")
            return result
        return self._comparison()

    def _comparison(self):
        left = self._operand()
        if self._peek() in ("=", "<", "<=", ">", ">=", "<>"):
            operator, right = self._take(), self._operand()
            if _MISSING in (left, right):
                return False
            return {
                "=": left == right,
                "<": left < right,
                "<=": left <= right,
                ">": left > right,
                ">=": left >= right,
                "<>": left != right,
            }[operator]
        return left

    def _operand(self):
        token = self._take()
        if token in ("attribute_exists", "attribute_not_exists", "contains", "size"):
            self._take("(")
            args = [self._operand()]
            while self._peek() == ",":
                self._take()
                args.append(self._operand())
            self._take(")")
            return self._function(token, args)
        if token.startswith(":"):
            return self.values[token]
        return self._resolve(token)

    def _function(self, name, args):
        if name == "attribute_exists":
            return args[0] is not _MISSING
        if name == "attribute_not_exists":
            return args[0] is _MISSING
        if name == "contains":
            return args[0] is not _MISSING and args[1] in args[0]
        return len(args[0]) if args[0] is not _MISSING else _MISSING  # size

    def _resolve(self, path):
        if self.row is None:
            return _MISSING
        match = _PATH.fullmatch(path)
        value = self.row.get(_attribute(match["name"], self.names), _MISSING)
        if match["index"] is not None and value is not _MISSING:
            index = int(match["index"])
            value = value[index] if index < len(value) else _MISSING
        return value


def _client_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def _reject_floats(value):
    if isinstance(value, float):
        raise TypeError("Float types are not supported. Use Decimal types instead.")
    if isinstance(value, dict):
        for inner in value.values():
            _reject_floats(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            _reject_floats(inner)


def entries(text, stores=(), units=None) -> list:
    """The entries the format parser reads from a message. Every line has to be readable."""
    results = [result for _, result in structured.parse(text, stores, units)]
    assert all(isinstance(result, Entry) for result in results), results
    return results


def put_event(item_id, sk, record):
    """Store an event given as a table record. Its time defaults to the one its sort key starts with."""
    record = {"at": sk.split("#", 1)[0], **record, "sk": sk}
    store.put_event(item_id, Event.from_record(record))


def no_ai(*args, **kwargs):
    """Stands in for ai.calls.match_item in tests where the matcher should have been enough."""
    raise AssertionError(f"unexpected AI item match: {args}")
