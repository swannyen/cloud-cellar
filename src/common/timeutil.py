"""Times and dates. Events are stored with ISO UTC times ("2026-10-09T10:00:00Z");
days are counted by the household's clock, Singapore time."""

from datetime import date, datetime, timedelta, timezone

SGT = timezone(timedelta(hours=8))  # Singapore has no daylight saving
ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def iso_utc(epoch_seconds) -> str:
    """An epoch time as the ISO UTC string events are stored with."""
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime(ISO_FORMAT)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime(ISO_FORMAT)


def parse_iso(iso) -> datetime:
    """An ISO time as stored ("...Z" or "+00:00") as an aware datetime."""
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def epoch(iso) -> float:
    return parse_iso(iso).timestamp()


def sgt_date(iso) -> date:
    """The Singapore date of an ISO time."""
    return parse_iso(iso).astimezone(SGT).date()


def sgt_date_at(epoch_seconds) -> date:
    """The Singapore date of an epoch time."""
    return datetime.fromtimestamp(epoch_seconds, SGT).date()


def sgt_noon(day) -> str:
    """Noon in Singapore on a day, as an ISO UTC string: the middle of that day, whatever the zone."""
    return iso_utc(datetime(day.year, day.month, day.day, 12, tzinfo=SGT).timestamp())


def month_key(epoch_seconds) -> str:
    """The Singapore-time month a moment falls in, as "yyyy-mm" (the STATS sort key)."""
    return datetime.fromtimestamp(epoch_seconds, SGT).strftime("%Y-%m")
