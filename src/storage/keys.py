"""How every record in the single table is keyed (PLAN.md §3). The only place key formats are built or read.

ITEM            / <item_id>                     an item
EVT#<item_id>   / <at>#<update_id>#<line>       one event of an item
USER#<user_id>  / <logged_at>#<update_id>#<line>  a recent event, for /undo
PEND#<update_id>#<line> / -                    a guessed match waiting for a tap
UPD#<update_id> / -                            a Telegram update already seen
STORE, UNIT, BRAND / <id>                      what people taught the bot
STATS / yyyy-mm, FX / yyyy-mm-dd               counters and exchange rates
"""

from dataclasses import dataclass

ITEM_PK = "ITEM"
STORE_PK = "STORE"
UNIT_PK = "UNIT"
BRAND_PK = "BRAND"
STATS_PK = "STATS"
FX_PK = "FX"
EVENT_PREFIX = "EVT#"
USER_PREFIX = "USER#"
PENDING_PREFIX = "PEND#"
UPDATE_PREFIX = "UPD#"
NO_SORT_KEY = "-"  # for records that are one of a kind under their pk
SEPARATOR = "#"


# --- Events -----------------------------------------------------------------


def event_pk(item_id) -> str:
    return f"{EVENT_PREFIX}{item_id}"


def item_id_of(pk) -> str:
    """The item an event partition belongs to: "EVT#rice" -> "rice"."""
    if not pk.startswith(EVENT_PREFIX):
        raise ValueError(f"not an event partition: {pk!r}")
    return pk[len(EVENT_PREFIX) :]


def is_event_pk(pk) -> bool:
    return pk.startswith(EVENT_PREFIX)


@dataclass(frozen=True)
class EventKey:
    """An event's sort key, read: when it happened, and which line of which message."""

    at: str
    update_id: str
    line: str


def event_sk(at, update_id, line) -> str:
    """The line number keeps two events for one item in one message from overwriting each other."""
    return SEPARATOR.join((at, str(update_id), str(line)))


def parse_event_sk(sk) -> EventKey | None:
    """The parts of "<at>#<update_id>#<line>", or None for a key in another form."""
    parts = sk.rsplit(SEPARATOR, 2)
    return EventKey(*parts) if len(parts) == 3 else None


def message_of(sk) -> str:
    """Which message an event came from: its sort key without the line, "<at>#<update_id>"."""
    return sk.rpartition(SEPARATOR)[0]


def event_order(sk) -> tuple:
    """Sort key for events: DynamoDB sorts "…#10" before "…#2", so the line is compared as a number."""
    message, _, line = sk.rpartition(SEPARATOR)
    return (message, int(line)) if line.isdigit() else (sk, 0)


# --- /undo, pending taps, dedupe ---------------------------------------------


def user_pk(user_id) -> str:
    return f"{USER_PREFIX}{user_id}"


def recent_sk(logged_at, sk) -> str:
    """A recent event's sort key: when it was logged, then the event's message and line.

    /undo goes by when an entry was logged, so an old receipt can be undone like anything else.
    """
    key = parse_event_sk(sk)
    if key is None:
        raise ValueError(f"not an event sort key: {sk!r}")
    return event_sk(logged_at, key.update_id, key.line)


def pending_pk(update_id, line) -> str:
    return f"{PENDING_PREFIX}{update_id}{SEPARATOR}{line}"


def update_pk(update_id) -> str:
    return f"{UPDATE_PREFIX}{update_id}"


def kind_of(pk) -> str:
    """What sort of record a partition holds: "EVT", "USER", "ITEM" and so on."""
    return pk.split(SEPARATOR, 1)[0]
