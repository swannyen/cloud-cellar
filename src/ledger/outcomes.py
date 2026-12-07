"""What became of each entry: recorded, or not and why. The bot turns these into reply text (bot/replies.py)."""

from collections import Counter
from dataclasses import dataclass, field

from common.datatypes import Entry, Event
from common.problems import Problem


@dataclass
class Recorded:  # pylint: disable=too-many-instance-attributes  # what the reply line says
    """An entry that was recorded as an event."""

    index: int  # its line in the message
    item: dict  # as it stands after the entry
    event: Event
    created: bool = False  # the item was made for this entry
    # The sender's phrase, when the item was a guess (a close spelling or the AI's match)
    guessed: str | None = None
    missed: tuple = ()  # what the AI gave that wasn't in the message
    verdict: dict | None = None  # pricing.verdict, for an entry with a price to compare
    in_home: dict | None = None  # PriceBook.home_comparison, for a foreign price
    # A purchase dated before a count or a run-out, which is why it leaves the stock as it was.
    already_counted: bool = False
    # A currency the price was in that isn't tracked, so it was left out
    untracked: str | None = None


@dataclass
class Rejected:
    """An entry that wasn't recorded, and why. item and guessed are set once the item was found."""

    problem: Problem
    entry: Entry
    item: dict | None = None
    guessed: str | None = None


@dataclass
class Applied:
    """What apply_entries did, filled in as it goes.

    If something fails part-way, recorded still says which items an event was
    written for, so the reply can say so instead of asking for the whole message again.
    """

    outcomes: list = field(default_factory=list)  # Recorded or Rejected, in entry order
    counts: Counter = field(default_factory=Counter)  # for /stats (store.STAT_NAMES)
    recorded: list = field(default_factory=list)  # item names, as each event is written

    @property
    def guesses(self) -> list:
        """The recorded entries whose item was a guess: they get the confirmation buttons."""
        return [
            outcome
            for outcome in self.outcomes
            if isinstance(outcome, Recorded) and outcome.guessed
        ]
