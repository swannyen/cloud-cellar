"""Dates on a line: when something happened ("on 15/09/2026") and when it expires ("exp jan 2028").

Always day first, Singapore style. Dates are never guessed at: something
date-like that isn't in the format is Problem.BAD_DATE, so the caller asks
instead of logging it as today.
"""

import calendar
import re
from datetime import date, timedelta

from common.datatypes import Expiry, OnDate
from common.problems import Problem

# A date with no year that fell this recently is taken as past, not as next year.
EXPIRED_WINDOW_DAYS = 14

_MONTHS = (
    "jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|aug|august|"
    "sep|sept|september|oct|october|nov|november|dec|december"
)
# The one date format: "on" and day/month, with the year if wanted. "on sale" stays an item word.
_ON_DATE = re.compile(
    r"(?<!\S)on\s+(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?(?=[,;.]?(?:\s|$))",
    re.IGNORECASE,
)
# What a date looks like when it isn't in the format. "@7/11" is a shop; "@ntuc 15/9" is a shop and a date.
_STORE_LIKE_A_DATE = re.compile(r"\d{1,2}/\d{1,2}")
# An expiry (PLAN.md §8.6): a word, then the date. Read before anything else, so that
# "exp 31/12" isn't a date in the wrong format and "expires on 31/12/2026" isn't the day it was bought.
_EXPIRY_WORD = re.compile(
    r"(?<![\w/])(?:exp\.?|expiry(?:\s+date)?|expires?|expiring|best\s+before|use\s+by)(?![\w])"
    r"(?:\s*:)?(?:\s+(?:in|on|by|is|date|of))?\s*",
    re.IGNORECASE,
)
_END = r"(?![\w/-])"
_EXPIRY_FORMS = [
    # 2026-12-31
    ("ymd", re.compile(rf"(\d{{4}})-(\d{{1,2}})-(\d{{1,2}}){_END}")),
    # 31/12/2026, 31/12/26
    ("dmy", re.compile(rf"(\d{{1,2}})/(\d{{1,2}})/(\d{{4}}|\d{{2}}){_END}")),
    # 01/2028
    ("my", re.compile(rf"(\d{{1,2}})/(\d{{4}}){_END}")),
    # 31/12, or 12/27 for Dec 2027
    ("ab", re.compile(rf"(\d{{1,2}})/(\d{{1,2}}){_END}")),
    # 31 dec, 31 dec 2027
    (
        "d_mon",
        re.compile(
            rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTHS})\.?(?:,?\s+(\d{{4}}))?{_END}",
            re.IGNORECASE,
        ),
    ),
    # Jan 2028, jan-2028
    ("mon_y", re.compile(rf"({_MONTHS})\.?[\s/-]*(\d{{4}}){_END}", re.IGNORECASE)),
    # dec
    ("mon", re.compile(rf"({_MONTHS})\.?{_END}", re.IGNORECASE)),
    # 5d, 2w, 3m
    (
        "in",
        re.compile(
            rf"(\d{{1,3}})\s*(d|days?|w|wks?|weeks?|m|mths?|months?){_END}",
            re.IGNORECASE,
        ),
    ),
]
_DATE_LIKE = re.compile(
    r"(?<![\w/.-])\d{1,2}/\d{1,2}(?:/\d+)?(?![\w/])"  # 15/9, or a year that can't be right
    r"|(?<![\w/.-])\d{1,2}[-.]\d{1,2}[-.]\d{2,4}(?![\w-])"  # 15-09-2026, 15.09.26
    r"|(?<![\w/.-])\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?![\w-])"  # 2026-09-15
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\b"  # 15 sep, 15th september
    rf"|\b(?:{_MONTHS})\s+\d{{1,2}}\b",  # sep 15
    re.IGNORECASE,
)


# --- When it happened ("on 15/09/2026") -----------------------------------------


def split_date(text):
    """Take the date out of a line or a message, wherever it is.

    Returns (the rest of the text, the date as written): an OnDate, None if
    there isn't one, or Problem.BAD_DATE for something date-like that isn't in
    the format, or for two different dates, since nothing says which belongs to what.
    """
    written = set(_ON_DATE.findall(text))
    rest = " ".join(_ON_DATE.sub(" ", text).split())
    typed_store = rest.partition("@")[2].strip()
    without_store = (
        rest.partition("@")[0] if _STORE_LIKE_A_DATE.fullmatch(typed_store) else rest
    )
    if len(written) > 1 or _DATE_LIKE.search(without_store):
        return rest, Problem.BAD_DATE
    if not written:
        return rest, None
    day, month, year = written.pop()
    return rest, OnDate(
        day=int(day),
        month=int(month),
        year=int(year) if year else None,
        written="/".join(filter(None, (day, month, year))),
    )


def resolve_date(on, today) -> date | Problem:
    """The day a written date means, or Problem.BAD_DATE / FUTURE_DATE. today is a date.

    3/9 is 3 September, and 9/15 isn't a date. A date with no year is the last
    time it came round. Nothing is logged ahead of time, so a date still to
    come can only be a mistake.
    """
    if on is Problem.BAD_DATE:
        return Problem.BAD_DATE
    try:
        if on.year is not None:
            day = date(_full_year(on.year), on.month, on.day)
            return Problem.FUTURE_DATE if day > today else day
        day = date(today.year, on.month, on.day)
        return day if day <= today else date(today.year - 1, on.month, on.day)
    except ValueError:
        return Problem.BAD_DATE


# --- When it expires ("exp jan 2028") -----------------------------------------------


def split_expiry(text):
    """Take the expiry off a line, wherever it is: (the rest of the line, the expiry as read).

    The expiry is None if there isn't one, or an Expiry for resolve_expiry. It
    is Problem.BAD_EXPIRY for an expiry word with no date it can read after it,
    or for two different expiries, since nothing says which is right.
    """
    found, rest, start = [], "", 0
    for word in _EXPIRY_WORD.finditer(text):
        if word.start() < start:
            continue  # inside the expiry just read
        expiry = _expiry_at(text, word.end())
        if expiry is None:
            return " ".join(text.split()), Problem.BAD_EXPIRY
        found.append(expiry)
        rest += text[start : word.start()] + " "
        start = word.end() + len(expiry.written)
    rest = " ".join((rest + text[start:]).split())
    if len({expiry.written.lower() for expiry in found}) > 1:
        return rest, Problem.BAD_EXPIRY
    return rest, (found[0] if found else None)


def read_expiry(text):
    """The expiry in a piece of free text, copied with its word ("expires Jan 2028") or without it ("Jan 2028").

    Returns what split_expiry would, or None.
    """
    expiry = split_expiry(text)[1]
    if expiry is None:
        return _expiry_at(text.strip(), 0, whole=True)
    return expiry


def strip_expiries(text) -> str:
    """The text without any expiry in it, line by line: what is left to look for a date in."""
    lines = []
    for line in text.splitlines():
        rest, expiry = split_expiry(line)
        lines.append(line if expiry is Problem.BAD_EXPIRY else rest)
    return "\n".join(lines)


def resolve_expiry(  # pylint: disable=too-many-return-statements  # one per written form
    expiry, today
) -> date | Problem:
    """The day an expiry means, or Problem.BAD_EXPIRY for a date that doesn't exist. today is a date.

    A month on its own ("Jan 2028", "12/27", "01/2028") means the first day of
    that month: nobody can tell how far into the month it lasts, and it is
    better to use something early than to use it after its date. A date with
    no year is the next time it comes round, unless it fell in the last two
    weeks, which is more likely something already past its date than something
    a year away. For a month with no year, that goes by the month's last day.
    """
    kind, values = expiry.kind, expiry.values
    try:
        if kind in ("ymd", "dmy"):
            year, month, day = values if kind == "ymd" else values[::-1]
            return date(_full_year(year), month, day)
        if kind in ("my", "mon_y"):
            return date(values[1], values[0], 1)
        if kind == "ab":
            first, second = values
            if second > 12:
                return date(_full_year(second), first, 1)  # 12/27: December 2027
            return _coming(today, second, first)
        if kind == "d_mon":
            day, month, year = values
            return date(year, month, day) if year else _coming(today, month, day)
        if kind == "mon":
            cutoff = today - timedelta(days=EXPIRED_WINDOW_DAYS)
            recent = _month_end(today.year, values[0]) >= cutoff
            return date(today.year if recent else today.year + 1, values[0], 1)
        return _after(today, *values)
    except ValueError:
        return Problem.BAD_EXPIRY


def _after(today, count, unit) -> date:
    """ "exp 5d", "2w", "3m": that long from today. A month on goes to the same day, or the month's last."""
    if unit == "m":
        month = today.month - 1 + count
        year, month = today.year + month // 12, month % 12 + 1
        return date(year, month, min(today.day, calendar.monthrange(year, month)[1]))
    return today + timedelta(days=count * (7 if unit == "w" else 1))


def _expiry_at(text, position, whole=False):
    """The expiry date written at a position in the text, as an Expiry, or None."""
    for kind, form in _EXPIRY_FORMS:
        found = form.match(text, position)
        if found and (not whole or found.end() == len(text)):
            return Expiry(kind, _expiry_values(kind, found), found[0])
    return None


def _expiry_values(kind, found) -> tuple:
    if kind in ("d_mon", "mon_y", "mon"):
        groups = list(found.groups())
        index = 1 if kind == "d_mon" else 0
        groups[index] = _month_number(groups[index])
        return tuple(int(group) if group is not None else None for group in groups)
    if kind == "in":
        return int(found[1]), found[2][0].lower()
    return tuple(int(group) for group in found.groups())


def _month_number(name) -> int:
    return [month.lower() for month in calendar.month_abbr].index(name[:3].lower())


def _month_end(year, month):
    return date(year, month, calendar.monthrange(year, month)[1])


def _full_year(year) -> int:
    return year + 2000 if year < 100 else year


def _coming(today, month, day):
    """The next time a day and month come round, or this year's if it fell in the last two weeks."""
    this_year = date(today.year, month, day)
    if this_year >= today - timedelta(days=EXPIRED_WINDOW_DAYS):
        return this_year
    return date(today.year + 1, month, day)
