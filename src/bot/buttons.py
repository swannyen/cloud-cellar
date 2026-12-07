"""Button taps (PLAN.md §4.3). Phase 1a has the match confirmations; nudge buttons arrive in Phase 3.

A guessed match is recorded straight away and shown with two buttons:
"m:same:<update_id>:<line>" keeps it and saves the phrase as an alias, and
"m:new:<update_id>:<line>" moves the entry to a new item made from the phrase.
This module is the only place that writes or reads that button data.
"""

import logging
from dataclasses import dataclass

from bot import replies, telegram_api
from common.limits import MAX_BUTTON_NAME
from ledger import apply
from ledger.items import new_item_name
from storage import store

logger = logging.getLogger()

MATCH_PREFIX = "m"
SAME, NEW = "same", "new"


@dataclass(frozen=True)
class MatchTap:
    """A tapped match button, read from its callback data."""

    choice: str  # SAME or NEW
    update_id: str
    line: str

    @property
    def suffix(self) -> str:
        """What every button for this entry's line ends with."""
        return f":{self.update_id}:{self.line}"


def confirm_rows(applied, update_id) -> list:
    """The button rows for a reply: one row for each entry whose item was a guess."""
    return [
        _confirm_row(update_id, outcome.index, outcome.guessed)
        for outcome in applied.guesses
    ]


def read_tap(data):
    """The MatchTap in a button's callback data, or None for data in another form."""
    parts = (data or "").split(":")
    if len(parts) == 4 and parts[0] == MATCH_PREFIX and parts[1] in (SAME, NEW):
        return MatchTap(parts[1], parts[2], parts[3])
    return None


def handle(callback, chat_id):
    """Act on one tap, tell the person what happened, and take the tapped buttons away."""
    tap = read_tap(callback.get("data"))
    toast = ""
    if tap is not None:
        toast = _confirm_match(tap)
        _remove_buttons(callback, chat_id, tap.suffix)
        logger.info(
            "button %s for update %s line %s", tap.choice, tap.update_id, tap.line
        )
    telegram_api.answer_callback_query(callback["id"], toast)


def _confirm_row(update_id, index, phrase) -> list:
    name = new_item_name(phrase)
    if len(name) > MAX_BUTTON_NAME:
        name = name[: MAX_BUTTON_NAME - 1] + "…"
    return [
        ("Same item", f"{MATCH_PREFIX}:{SAME}:{update_id}:{index}"),
        (f"New item: {name}", f"{MATCH_PREFIX}:{NEW}:{update_id}:{index}"),
    ]


def _confirm_match(tap) -> str:
    """Do what was tapped. The pending match is taken in one step, so a second tap finds nothing,
    and put back if acting on it fails, so the person can tap again."""
    pending = store.take_pending(tap.update_id, tap.line)
    if pending is None:
        return replies.TOO_OLD_TO_CHANGE
    try:
        if tap.choice == SAME:
            item = apply.confirm_same(pending)
            toast = replies.alias_toast(pending.phrase, item) if item else None
        else:
            item = apply.split_into_new_item(pending)
            toast = replies.new_item_toast(item) if item else None
    except Exception:
        store.put_pending(tap.update_id, tap.line, pending)
        raise
    return toast or replies.ENTRY_WAS_UNDONE


def _remove_buttons(callback, chat_id, suffix):
    """Drop the row that was tapped; rows for other entries in the same reply stay."""
    message = callback.get("message") or {}
    rows = (message.get("reply_markup") or {}).get("inline_keyboard") or []
    kept = [
        row
        for row in rows
        if not any(button.get("callback_data", "").endswith(suffix) for button in row)
    ]
    if "message_id" in message and len(kept) != len(rows):
        telegram_api.edit_buttons(chat_id, message["message_id"], kept)
