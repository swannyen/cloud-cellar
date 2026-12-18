"""Telegram Bot API calls over urllib (no third-party client)."""

import json
import urllib.error
import urllib.request

from common import settings

API_BASE = "https://api.telegram.org"
TIMEOUT_SECONDS = 10
MAX_MESSAGE_LENGTH = 4096  # Telegram's limit for one message
MAX_TOAST_LENGTH = 200  # and for the note shown after a button tap
# Telegram's answer to an edit that changes nothing.
NOT_MODIFIED = "message is not modified"


class TelegramError(Exception):
    """A Bot API call failed. The message never includes the bot token."""


def send_message(
    chat_id: int, text: str, reply_to: int | None = None, buttons: list | None = None
) -> dict:
    """Send plain text, optionally as a reply to one of the chat's messages.

    buttons is a list of rows, each a list of (label, callback data) pairs.
    """
    if len(text) > MAX_MESSAGE_LENGTH:
        text = text[: MAX_MESSAGE_LENGTH - 1] + "…"
    payload = {"chat_id": chat_id, "text": text}
    if reply_to is not None:
        # Still send if the original message has been deleted in the meantime.
        payload["reply_parameters"] = {
            "message_id": reply_to,
            "allow_sending_without_reply": True,
        }
    if buttons:
        payload["reply_markup"] = keyboard(buttons)
    return _call("sendMessage", payload)


def answer_callback_query(callback_id: str, text: str = ""):
    """Stop the button's spinner, with a short note shown to the person who tapped."""
    return _call(
        "answerCallbackQuery",
        {"callback_query_id": callback_id, "text": text[:MAX_TOAST_LENGTH]},
    )


def edit_buttons(chat_id: int, message_id: int, rows: list):
    """Replace a message's buttons. rows is Telegram's own inline_keyboard list; empty removes them.

    Buttons that are already as asked are not an error: a second tap on a row,
    before the first tap took the row away on the person's screen, asks for the
    same change again. Returns None then.
    """
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "reply_markup": {"inline_keyboard": rows},
    }
    try:
        return _call("editMessageReplyMarkup", payload)
    except TelegramError as err:
        if NOT_MODIFIED in str(err):
            return None
        raise


def keyboard(buttons: list) -> dict:
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": data} for label, data in row]
            for row in buttons
        ]
    }


def _call(method: str, payload: dict):
    request = urllib.request.Request(
        f"{API_BASE}/bot{settings.secret('telegram-token')}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    # The request URL contains the token, so errors are re-raised without the
    # original exception attached ("from None") to keep it out of the logs.
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except urllib.error.HTTPError as err:
        raise TelegramError(f"{method}: HTTP {err.code} {_description(err)}") from None
    except OSError as err:  # URLError, timeouts, connection resets
        raise TelegramError(f"{method}: {type(err).__name__}") from None
    if not body.get("ok"):
        raise TelegramError(f"{method}: {body.get('description', 'not ok')}")
    return body["result"]


def _description(err: urllib.error.HTTPError) -> str:
    """Telegram explains a failed call in the JSON body's "description"."""
    try:
        return json.load(err).get("description", "")
    except ValueError:
        return ""
