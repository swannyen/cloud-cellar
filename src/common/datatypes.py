"""The shapes data takes between the parser, the AI checks, the ledger and the table.

Entries are what a message says (in memory only). Events are what is stored for
an item: store.py turns them into table records and back. Items are still plain
dicts, as store.py returns them (see ledger/items.py).
"""

from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum

from common.actions import Action
from common.problems import Problem


@dataclass(frozen=True)
class Sender:
    """Who sent a message."""

    id: int
    name: str


class QuantityKind(StrEnum):
    """What a written quantity counts."""

    PACKS = "packs"  # a count of packs: "2", "2 boxes"
    AMOUNT = "amount"  # an amount in base units: "3kg", "10 rolls"
    PACKS_OF = "packs_of"  # packs x size: "2x10", "2 packs of 10 rolls"


@dataclass(frozen=True)
class Quantity:
    """A quantity as written, before it is worked out for an item (see parsing.quantity)."""

    kind: QuantityKind
    packs: float | None = None
    amount: float | None = None  # AMOUNT only, in base units
    size: float | None = None  # PACKS_OF only: base units in one pack
    unit: str | None = None  # the base unit written, or None for the item's own
    bare: bool = False  # a number with no unit or pack word, in free text

    @classmethod
    def of_packs(cls, packs, bare=False) -> "Quantity":
        return cls(QuantityKind.PACKS, packs=packs, bare=bare)

    @classmethod
    def of_amount(cls, amount, unit) -> "Quantity":
        return cls(QuantityKind.AMOUNT, amount=amount, unit=unit)

    @classmethod
    def packs_of(cls, packs, size, unit=None) -> "Quantity":
        return cls(QuantityKind.PACKS_OF, packs=packs, size=size, unit=unit)


ONE_PACK = Quantity.of_packs(1)  # what an entry with no quantity means


@dataclass(frozen=True)
class Amount:
    """An entry's total for one item, in the item's base unit."""

    qty: float | None
    packs: float | None = None
    units_per_pack: float | None = None  # only when written as packs x size


NO_AMOUNT = Amount(None)  # for entries that carry no quantity


@dataclass(frozen=True)
class OnDate:
    """A date written on an entry ("on 15/09/2026"). year is None when it isn't written."""

    day: int
    month: int
    year: int | None
    written: str


@dataclass(frozen=True)
class Expiry:
    """An expiry as written, for parsing.dates.resolve_expiry. values depend on kind."""

    kind: str
    values: tuple
    written: str


@dataclass
class Entry:  # pylint: disable=too-many-instance-attributes  # one field per thing a line can say
    """One thing that happened to one item, as a message says it.

    Made by the format parser or, from the AI fallback's output, by
    ai.grounding. A None means "not given".
    """

    action: Action | str
    phrase: str
    raw: str = ""
    quantity: Quantity | None = None
    total_price: float | None = None  # in `currency`
    currency: str | None = None
    # The base-currency price written beside a foreign one
    total_price_home: float | None = None
    store: str | None = None
    store_is_new: bool = False
    # Problem.BAD_DATE when the message has a date that isn't in the format.
    on: OnDate | Problem | None = None
    expiry: Expiry | None = None
    description: str | None = None  # "pink": what tells this pack from the others
    brand: str | None = None
    explicit: bool = False  # began with "+", "-", "?" or an entry command
    # Only on entries read by the AI fallback:
    free_text: bool = False
    item_id: str | None = None  # the known item the model picked
    base_unit: str | None = None  # for a new item
    adds: bool = False  # "I have another 3": added to the count, not a new count
    missed: tuple = ()  # what the model gave that isn't in the message
    untracked_currency: str | None = None


@dataclass
class Event:  # pylint: disable=too-many-instance-attributes  # one field per stored attribute
    """One recorded event of an item, as it is stored. sk is set once it has a place in the table.

    Older events lack some attributes (no qty, no currency): readers allow for
    that. Attributes this code doesn't know are kept in `extra`, so rewriting an
    event never drops them.
    """

    action: Action | str
    at: str  # when it happened, ISO UTC
    sk: str | None = None
    qty: float | None = None
    packs: float | None = None
    units_per_pack: float | None = None
    total_price: float | None = None
    unit_price: float | None = None
    # What the price was paid in (the base currency when there is none), and the base currency itself.
    currency: str | None = None
    home_currency: str | None = None
    total_price_home: float | None = None
    unit_price_home: float | None = None
    fx_to_home: float | None = None
    fx_date: str | None = None
    fx_source: str | None = None
    store: str | None = None
    brand: str | None = None
    adds: bool | None = None  # True on a count that added to what was there
    expires_on: str | None = None
    description: str | None = None
    user_id: int | None = None
    user_name: str | None = None
    raw_text: str | None = None
    source: str | None = None
    parse_path: str | None = None
    # When the message was sent, only on an entry dated in the past
    logged_at: str | None = None
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_record(cls, record: dict) -> "Event":
        known = {item.name for item in fields(cls)} - {"extra"}
        values = {key: value for key, value in record.items() if key in known}
        extra = {
            key: value
            for key, value in record.items()
            if key not in known and key != "pk"
        }
        return cls(**values, extra=extra)

    def to_record(self) -> dict:
        """The attributes to store, without the keys. None values are left out by store.py."""
        record = {
            key: value
            for key, value in asdict(self).items()
            if key not in ("sk", "extra")
        }
        return {**self.extra, **record}


@dataclass(frozen=True)
class PendingMatch:
    """A guessed match waiting for a button tap: "same item" or "new item"."""

    phrase: str
    matched_item_id: str
    event_pk: str
    event_sk: str
    base_unit: str

    @classmethod
    def from_record(cls, record: dict) -> "PendingMatch":
        return cls(**{item.name: record[item.name] for item in fields(cls)})

    def to_record(self) -> dict:
        return asdict(self)
