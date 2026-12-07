"""Webhook entry point: verify secret -> dedupe -> allowed-chat filter -> route.

Flow is PLAN.md §4.1. Commands go to bot/commands.py, button taps to
bot/buttons.py, and everything else to bot/chat.py (the pipeline in PLAN.md §5:
format first, AI last). The nudge buttons arrive in Phase 3.
"""

import base64
import hmac
import json
import logging
import time

from bot import buttons, chat, commands, replies, telegram_api
from common import settings
from common.datatypes import Sender
from ledger.outcomes import Applied
from parsing import structured
from storage import store

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Function URLs lowercase header names.
SECRET_HEADER = "x-telegram-bot-api-secret-token"


def lambda_handler(event, _context):
    # If the secret can't be loaded this raises and the caller gets a 5xx:
    # nothing is processed without authentication.
    if not _secret_ok(event):
        logger.warning("rejected: missing or wrong secret header")
        return _response(403, {"ok": False})

    reply_chat = None  # set only once the chat has passed the allow-list
    update = {}
    applied = Applied()  # what got recorded, for the reply if something fails part-way
    try:
        update = _parse_update(event)
        update_id = update["update_id"]
        if not store.first_delivery(update_id):
            logger.info("update %s: duplicate, skipped", update_id)
            return _response(200, {"ok": True})
        chat_id = _chat_id(update)
        if chat_id not in settings.get().allowed_chat_ids:
            logger.info("update %s: chat %s not allowed, ignored", update_id, chat_id)
            return _response(200, {"ok": True})
        reply_chat = chat_id
        _route(update, chat_id, applied)
    except Exception:  # pylint: disable=broad-exception-caught
        # Always 200 from here on, so Telegram doesn't retry in a loop.
        logger.exception("failed to process update")
        if reply_chat is not None:
            _send_error_reply(reply_chat, update, applied)
    return _response(200, {"ok": True})


def _secret_ok(event) -> bool:
    supplied = (event.get("headers") or {}).get(SECRET_HEADER)
    expected = settings.secret("webhook-secret")
    if not supplied or not expected:
        return False
    return hmac.compare_digest(supplied.encode(), expected.encode())


def _parse_update(event) -> dict:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    return json.loads(body)


def _chat_id(update):
    message = (
        update.get("message")
        or (update.get("callback_query") or {}).get("message")
        or {}
    )
    return (message.get("chat") or {}).get("id")


def _message_id(update):
    if not isinstance(update, dict):
        return None
    return (update.get("message") or {}).get("message_id")


def _route(update, chat_id, applied):
    callback = update.get("callback_query")
    if callback:
        buttons.handle(callback, chat_id)
        return
    message = update.get("message") or {}
    sender = message.get("from") or {}
    text = (message.get("text") or message.get("caption") or "").strip()
    if not text or sender.get("is_bot"):
        return
    update_id = update["update_id"]
    sender = Sender(sender.get("id", 0), sender.get("first_name") or "Someone")
    rows = []
    if text.startswith("/") and not structured.is_entry_command(text):
        command = text.split()[0].split("@")[0][:20]
        logger.info("update %s: command %s", update_id, command)
        reply = commands.handle(text, sender, now=int(time.time()))
    else:
        # Chat, or /add, /bought, /used and /stocktake, which are the format written as commands.
        sent_at = message.get("date") or int(time.time())
        reply, rows = chat.handle(update_id, text, sender, sent_at, applied)
        if not reply and text.startswith("/"):
            reply = replies.ENTRY_COMMAND_USAGE  # "/add" with nothing after it
    if reply:
        with_buttons = {"buttons": rows} if rows else {}
        telegram_api.send_message(
            chat_id, reply, reply_to=message.get("message_id"), **with_buttons
        )


def _send_error_reply(chat_id, update, applied):
    """Say something went wrong. If part of the message was already recorded, say what,
    so that sending it all again doesn't count those entries twice."""
    try:
        callback = update.get("callback_query") if isinstance(update, dict) else None
        if callback:
            telegram_api.answer_callback_query(callback["id"], replies.BUTTON_FAILED)
            return
        text = (
            replies.partly_recorded(applied.recorded)
            if applied.recorded
            else replies.ERROR_REPLY
        )
        telegram_api.send_message(chat_id, text, reply_to=_message_id(update))
    except Exception:  # pylint: disable=broad-exception-caught
        # Nothing more can be done.
        logger.exception("failed to send the error reply")


def _response(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body),
    }
