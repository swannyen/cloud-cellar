"""Handler tests: secret check, dedupe, allowed-chat filter and routing.

DynamoDB, Telegram and Claude are faked; nothing here touches AWS or the network.
Run from the repo root: python3 -m unittest discover -s tests -v
"""

import base64
import json
import os
import time
import unittest
from datetime import datetime
from unittest import mock

from fakes import FakeTable, no_ai

import handler
from ai import calls, claude_api
from bot import replies
from common import settings, timeutil
from ledger import apply
from storage import store

WEBHOOK_SECRET = "test-webhook-secret"
GROUP_CHAT = -1001234567890
OTHER_CHAT = 987654321
MESSAGE_ID = 10
SECRETS = {"webhook-secret": WEBHOOK_SECRET, "telegram-token": "test-token"}


def message_update(update_id=1, chat_id=GROUP_CHAT, text="/ping", **message_fields):
    message = {
        "message_id": MESSAGE_ID,
        "date": 1791555000,
        "chat": {"id": chat_id, "type": "group"},
        "from": {"id": 42, "is_bot": False, "first_name": "Mei"},
        "text": text,
    }
    message.update(message_fields)
    return {"update_id": update_id, "message": message}


def event(update, secret=WEBHOOK_SECRET, base64_body=False):
    body = json.dumps(update)
    headers = {"content-type": "application/json"}
    if secret is not None:
        headers[handler.SECRET_HEADER] = secret
    if base64_body:
        body = base64.b64encode(body.encode()).decode()
    return {"headers": headers, "body": body, "isBase64Encoded": base64_body}


class HandlerTestCase(unittest.TestCase):
    def setUp(self):
        self.table = FakeTable()
        patches = {
            "env": mock.patch.dict(os.environ, {"ALLOWED_CHAT_IDS": str(GROUP_CHAT)}),
            "secret": mock.patch.object(
                settings, "secret", side_effect=SECRETS.__getitem__
            ),
            "table": mock.patch.object(store, "_table", self.table),
            "send": mock.patch.object(handler.telegram_api, "send_message"),
            "match_item": mock.patch.object(calls, "match_item", side_effect=no_ai),
            "free_text": mock.patch.object(calls, "parse_free_text", side_effect=no_ai),
            "log": mock.patch.object(
                handler.logger, "exception"
            ),  # keep expected errors quiet
        }
        started = {name: patch.start() for name, patch in patches.items()}
        for patch in patches.values():
            self.addCleanup(patch.stop)
        self.send_message = started["send"]
        self.match_item = started["match_item"]
        self.parse_free_text = started["free_text"]

    def call(self, *args, **kwargs):
        return handler.lambda_handler(event(*args, **kwargs), None)

    def replies(self):
        return [call.args[1] for call in self.send_message.call_args_list]

    def add_item(self, item_id, name, base_unit, aliases=(), **fields):
        store.create_item(
            {
                "item_id": item_id,
                "name": name,
                "base_unit": base_unit,
                "aliases": list(aliases),
                **fields,
            }
        )

    def stats(self, month="2026-10"):
        return {name: count for name, count in store.get_stats(month).items() if count}


class SecretCheckTest(HandlerTestCase):
    def test_missing_header_is_403_and_does_no_work(self):
        response = self.call(message_update(), secret=None)
        self.assertEqual(response["statusCode"], 403)
        self.assertEqual(self.table.rows, {})
        self.send_message.assert_not_called()

    def test_wrong_secret_is_403_and_does_no_work(self):
        response = self.call(message_update(), secret="not-the-secret")
        self.assertEqual(response["statusCode"], 403)
        self.assertEqual(self.table.rows, {})
        self.send_message.assert_not_called()

    def test_empty_secret_is_403(self):
        self.assertEqual(self.call(message_update(), secret="")["statusCode"], 403)

    def test_non_ascii_secret_is_403_not_a_crash(self):
        self.assertEqual(
            self.call(message_update(), secret="sécret")["statusCode"], 403
        )

    def test_no_headers_at_all_is_403(self):
        response = handler.lambda_handler({"body": json.dumps(message_update())}, None)
        self.assertEqual(response["statusCode"], 403)

    def test_correct_secret_is_200_and_replies(self):
        response = self.call(message_update())
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"]), {"ok": True})
        self.send_message.assert_called_once_with(
            GROUP_CHAT, "pong", reply_to=MESSAGE_ID
        )


class DedupeTest(HandlerTestCase):
    def test_same_update_twice_gets_one_reply(self):
        first = self.call(message_update(update_id=7))
        second = self.call(message_update(update_id=7))
        self.assertEqual((first["statusCode"], second["statusCode"]), (200, 200))
        self.assertEqual(self.replies(), ["pong"])

    def test_different_updates_each_get_a_reply(self):
        self.call(message_update(update_id=7))
        self.call(message_update(update_id=8))
        self.assertEqual(self.send_message.call_count, 2)

    def test_marker_has_plan_key_and_two_day_ttl(self):
        before = int(time.time())
        self.call(message_update(update_id=42))
        marker = self.table.rows[("UPD#42", "-")]
        two_days = 2 * 24 * 60 * 60
        self.assertGreaterEqual(marker["ttl"], before + two_days)
        self.assertLessEqual(marker["ttl"], int(time.time()) + two_days)

    def test_dynamodb_error_returns_200_without_reply(self):
        self.table.fail_with = "ProvisionedThroughputExceededException"
        response = self.call(message_update())
        self.assertEqual(response["statusCode"], 200)
        self.send_message.assert_not_called()
        handler.logger.exception.assert_called_once()


class AllowedChatTest(HandlerTestCase):
    def test_other_chat_gets_no_reply_and_nothing_is_recorded(self):
        self.add_item("rice", "Rice", "g")
        response = self.call(message_update(chat_id=OTHER_CHAT, text="+ rice 2"))
        self.assertEqual(response["statusCode"], 200)
        self.send_message.assert_not_called()
        self.assertEqual(self.table.keys("EVT#"), [])

    def test_callback_query_from_other_chat_gets_no_reply(self):
        update = {
            "update_id": 3,
            "callback_query": {
                "id": "1",
                "data": "a:bought:rice",
                "message": {"chat": {"id": OTHER_CHAT}},
            },
        }
        self.assertEqual(self.call(update)["statusCode"], 200)
        self.send_message.assert_not_called()

    def test_update_without_a_chat_gets_no_reply(self):
        self.assertEqual(self.call({"update_id": 4})["statusCode"], 200)
        self.send_message.assert_not_called()

    def test_empty_allow_list_ignores_everything(self):
        with mock.patch.dict(os.environ, {"ALLOWED_CHAT_IDS": ""}):
            self.call(message_update())
        self.send_message.assert_not_called()

    def test_several_ids_with_spaces_are_all_allowed(self):
        with mock.patch.dict(
            os.environ, {"ALLOWED_CHAT_IDS": f"-4123456789, {OTHER_CHAT}"}
        ):
            self.call(message_update(update_id=1, chat_id=OTHER_CHAT))
            self.call(message_update(update_id=2, chat_id=-4123456789))
            self.call(message_update(update_id=3, chat_id=GROUP_CHAT))
        self.assertEqual(
            [call.args[0] for call in self.send_message.call_args_list],
            [OTHER_CHAT, -4123456789],
        )


class CommandRouteTest(HandlerTestCase):
    def test_ping_with_bot_name_suffix(self):
        self.call(message_update(text="/ping@bettynuffbot"))
        self.assertEqual(self.replies(), ["pong"])

    def test_help_shows_the_format_and_the_commands(self):
        self.call(message_update(text="/help"))
        self.assertEqual(self.replies(), [replies.HELP])
        self.assertIn("/undo", replies.HELP)

    def test_list_rename_and_forget_are_routed(self):
        self.add_item("toilet-paper", "Toilet paper", "roll", ["loo roll"])
        self.call(message_update(update_id=1, text="/list@bettynuffbot loo roll"))
        self.call(message_update(update_id=2, text="/forget alias loo roll"))
        self.call(
            message_update(update_id=3, text="/rename toilet paper = bathroom tissue")
        )
        self.call(message_update(update_id=4, text="/list"))
        listed, forgot, renamed, usage = self.replies()
        self.assertEqual(
            listed,
            "Toilet paper (toilet-paper)\nLeft: not counted yet\nAlso called: loo roll",
        )
        self.assertEqual(forgot, 'Forgot "loo roll". It used to mean Toilet paper.')
        self.assertIn("Renamed Toilet paper to Bathroom tissue", renamed)
        self.assertEqual(usage, replies.LIST_USAGE)

    def test_alias_and_stats_are_routed(self):
        self.add_item("toilet-paper", "Toilet paper", "roll")
        self.call(message_update(update_id=1, text="/alias loo roll = toilet paper"))
        self.call(message_update(update_id=2, text="/stats"))
        self.assertEqual(
            self.replies()[0], 'Got it: "loo roll" now means Toilet paper.'
        )
        self.assertIn(
            datetime.now(timeutil.SGT).strftime("%B %Y so far:"), self.replies()[1]
        )

    def test_unknown_command_gets_no_reply(self):
        self.call(message_update(text="/somethingelse"))
        self.send_message.assert_not_called()

    def test_base64_body_is_decoded(self):
        self.call(message_update(), base64_body=True)
        self.assertEqual(self.replies(), ["pong"])

    def test_malformed_body_returns_200(self):
        bad = {"headers": {handler.SECRET_HEADER: WEBHOOK_SECRET}, "body": "not json"}
        self.assertEqual(handler.lambda_handler(bad, None)["statusCode"], 200)
        self.send_message.assert_not_called()

    def test_telegram_failure_returns_200_and_tries_an_apology(self):
        self.send_message.side_effect = handler.telegram_api.TelegramError(
            "sendMessage: HTTP 500"
        )
        response = self.call(message_update())
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(self.replies(), ["pong", replies.ERROR_REPLY])


class FormatRouteTest(HandlerTestCase):
    def setUp(self):
        super().setUp()
        self.add_item("toilet-paper", "Toilet paper", "roll")
        self.add_item("dish-soap", "Dishwashing liquid", "ml", ["dish soap"])

    def test_a_failure_after_part_of_a_message_is_recorded_says_what_was(self):
        real_refresh = apply.refresh_item

        def fails_on_dish_soap(item):
            if item["item_id"] == "dish-soap":
                raise RuntimeError("throttled")
            return real_refresh(item)

        with mock.patch.object(apply, "refresh_item", side_effect=fails_on_dish_soap):
            response = self.call(
                message_update(
                    update_id=5,
                    text="+ toilet paper 2x10 $12.90 @fairprice\n- dish soap",
                )
            )
        self.assertEqual(response["statusCode"], 200)
        # Both events were written before the failure, so "please try again" would count them twice.
        self.assertEqual(
            self.replies(),
            [replies.partly_recorded(["Toilet paper", "Dishwashing liquid"])],
        )
        self.assertEqual(len(store.list_events("toilet-paper")), 1)
        self.assertEqual(len(store.list_events("dish-soap")), 1)

    def test_a_failure_before_anything_is_recorded_asks_to_try_again(self):
        with mock.patch.object(store, "put_event", side_effect=RuntimeError("down")):
            self.call(message_update(update_id=5, text="- dish soap"))
        self.assertEqual(self.replies(), [replies.ERROR_REPLY])

    def test_entries_are_recorded_and_confirmed_in_one_reply_to_the_message(self):
        self.call(
            message_update(
                update_id=5, text="+ toilet paper 2x10 $12.90 @fairprice\n- dish soap"
            )
        )
        self.send_message.assert_called_once_with(
            GROUP_CHAT,
            "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls) for $12.90 at FairPrice ($0.65/roll). First price recorded.\n"
            "✓ Dishwashing liquid: marked finished.",
            reply_to=MESSAGE_ID,
        )
        self.assertEqual(len(self.table.keys("EVT#")), 2)
        self.assertEqual(self.stats(), {"lines_structured": 2})
        self.match_item.assert_not_called()

    def test_event_time_is_when_the_message_was_sent(self):
        self.call(message_update(text="- dish soap", date=1791555000))
        self.assertEqual(store.list_events("dish-soap")[0].at, "2026-10-09T14:10:00Z")

    def test_stats_go_to_the_singapore_month_of_the_message(self):
        # 2026-10-31 16:30 UTC is already 1 November in Singapore.
        self.call(message_update(text="- dish soap", date=1793464200))
        self.assertEqual(self.stats("2026-11"), {"lines_structured": 1})
        self.assertEqual(self.stats("2026-10"), {})

    def test_line_that_cannot_be_read_gets_the_format_hint(self):
        self.call(message_update(text="+ 2 3"))
        self.assertEqual(self.replies(), [replies.FORMAT_HINT])
        self.assertEqual(self.stats(), {"lines_rejected": 1})
        self.match_item.assert_not_called()

    def test_hint_is_sent_once_after_the_lines_that_could_be_read(self):
        self.call(message_update(text="+ 2 3\n- dish soap\n+ $5"))
        self.assertEqual(
            self.replies(),
            ["✓ Dishwashing liquid: marked finished.\n" + replies.FORMAT_HINT],
        )
        self.assertEqual(self.stats(), {"lines_structured": 1, "lines_rejected": 2})

    def test_a_question_about_the_pack_size_is_the_reply_and_nothing_is_recorded(self):
        self.call(message_update(text="+ toilet paper 2 $12.90"))
        self.assertEqual(
            self.replies(),
            [
                "How many in each pack of Toilet paper? Resend like: + toilet paper 2x10rolls $12.90 — "
                "or write 2rolls if you mean single rolls."
            ],
        )
        self.assertEqual(self.table.keys("EVT#"), [])
        self.assertEqual(self.stats(), {"lines_rejected": 1})

    def test_guessed_match_is_sent_with_its_buttons(self):
        self.match_item.side_effect = None
        self.match_item.return_value = calls.ItemMatch(
            "toilet-paper", "Toilet paper", "roll"
        )
        self.call(message_update(update_id=8, text="+ loo roll 1x10 $6"))
        self.send_message.assert_called_once_with(
            GROUP_CHAT,
            '✓ Toilet paper: bought 1 pack of 10 rolls for $6.00 ($0.60/roll). First price recorded. (Read "loo roll" as Toilet paper.)',
            reply_to=MESSAGE_ID,
            buttons=[
                [("Same item", "m:same:8:0"), ("New item: Loo roll", "m:new:8:0")]
            ],
        )
        self.assertEqual(self.stats(), {"lines_structured": 1, "ai_match_calls": 1})

    def test_taught_brands_are_used(self):
        self.add_item(
            "facial-masks",
            "Facial masks",
            "piece",
            pack_size=5,
            pack_size_set_at="2026-10-01T00:00:00Z",
        )
        self.call(message_update(update_id=1, text="/brand kans"))
        self.call(
            message_update(
                update_id=2, text="bought 2 kans facial masks for 1.96 from Taobao"
            )
        )
        self.send_message.assert_called_with(
            GROUP_CHAT,
            "✓ Facial masks: bought 2 packs × 5 pieces (10 pieces) for $1.96 at Taobao ($0.20/piece). First price recorded.",
            reply_to=MESSAGE_ID,
        )
        self.match_item.assert_not_called()

    def test_taught_unit_words_and_saved_stores_are_used(self):
        self.add_item("facial-masks", "Facial masks", "piece")
        store.save_unit("sticks", "pcs", "Mei")
        store.save_store("qoo10", "Qoo10", "2026-10-01T00:00:00Z")
        self.call(message_update(text="+ 2 sticks facial masks $1.96 from qoo10"))
        self.assertEqual(
            self.replies(),
            [
                "✓ Facial masks: bought 2 pieces for $1.96 at Qoo10 ($0.98/piece). First price recorded."
            ],
        )

    def test_symbol_line_the_ai_does_not_take_for_a_product_is_answered_not_dropped(
        self,
    ):
        self.match_item.side_effect = None
        self.match_item.return_value = calls.ItemMatch(None, "", "piece")
        self.call(
            message_update(update_id=1, text="+ mama lemon 2x500ml $5\n- dish soap")
        )
        self.assertEqual(
            self.replies(),
            [
                replies.not_a_product("mama lemon")
                + "\n✓ Dishwashing liquid: marked finished."
            ],
        )
        self.assertEqual(
            self.stats(),
            {"ai_match_calls": 1, "lines_rejected": 1, "lines_structured": 1},
        )
        # The same answer for a word keyword is taken as chat and gets nothing.
        self.send_message.reset_mock()
        self.call(message_update(update_id=2, text="have you eaten 2"))
        self.send_message.assert_not_called()

    def test_ai_failure_says_which_line_was_not_recorded(self):
        self.match_item.side_effect = claude_api.ClaudeError(
            "HTTP 529 overloaded_error"
        )
        with mock.patch.object(apply.logger, "exception"):
            response = self.call(message_update(text="+ loo roll 2x10"))
        self.assertEqual(response["statusCode"], 200)
        self.send_message.assert_called_once_with(
            GROUP_CHAT, replies.lookup_failed("loo roll"), reply_to=MESSAGE_ID
        )

    def test_photo_caption_is_read(self):
        self.call(message_update(text=None, caption="- dish soap"))
        self.assertEqual(self.replies(), ["✓ Dishwashing liquid: marked finished."])

    def test_stickers_and_other_bots_are_ignored(self):
        self.call(message_update(update_id=1, text=None, sticker={"file_id": "x"}))
        bot_message = message_update(update_id=2, text="- dish soap")
        bot_message["message"]["from"]["is_bot"] = True
        self.call(bot_message)
        self.send_message.assert_not_called()
        self.assertEqual(self.table.keys("EVT#"), [])

    def test_counter_failure_does_not_cost_the_reply(self):
        with mock.patch.object(
            store, "add_stats", side_effect=RuntimeError("throttled")
        ):
            self.call(message_update(text="- dish soap"))
        self.assertEqual(self.replies(), ["✓ Dishwashing liquid: marked finished."])
        handler.logger.exception.assert_called_once()


class EntryCommandTest(HandlerTestCase):
    """/add, /bought and /used are the format written as commands: "+" and "-" under other names."""

    def setUp(self):
        super().setUp()
        self.add_item("toilet-paper", "Toilet paper", "roll")
        self.add_item("dish-soap", "Dishwashing liquid", "ml", ["dish soap"])

    def test_add_and_bought_record_a_purchase_like_the_plus_sign(self):
        self.call(
            message_update(update_id=1, text="+ toilet paper 2x10 $12.90 @fairprice")
        )
        self.call(
            message_update(update_id=2, text="/add toilet paper 2x10 $12.90 @fairprice")
        )
        self.call(
            message_update(
                update_id=3,
                text="/bought@bettynuffbot toilet paper 2x10 $12.90 @fairprice",
            )
        )
        self.assertEqual(
            self.replies(),
            [
                "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls) for $12.90 at FairPrice ($0.65/roll). First price recorded."
            ]
            + [
                "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls) for $12.90 at FairPrice ($0.65/roll). 🔥 As good as your best: $0.65/roll at FairPrice."
            ]
            * 2,
        )
        events = store.list_events("toilet-paper")
        self.assertEqual([event.qty for event in events], [20, 20, 20])
        self.assertEqual(events[1].raw_text, "/add toilet paper 2x10 $12.90 @fairprice")
        self.assertEqual(self.stats(), {"lines_structured": 3})
        self.match_item.assert_not_called()

    def test_used_with_a_quantity_takes_that_much_off_the_stock(self):
        self.call(message_update(update_id=1, text="/add toilet paper 3x10"))
        self.call(message_update(update_id=2, text="/used toilet paper 1"))
        self.assertEqual(
            self.replies()[1],
            "✓ Toilet paper: used 1 pack of 10 rolls, 20 rolls (2 packs) left.",
        )
        self.assertEqual(store.get_item("toilet-paper")["stock_est"], 20)

    def test_used_without_an_amount_is_one_pack_and_minus_means_it_ran_out(self):
        self.call(message_update(update_id=1, text="/add dish soap 2x500ml"))
        self.call(message_update(update_id=2, text="/used dish soap"))
        self.assertEqual(
            self.replies()[1],
            "✓ Dishwashing liquid: used 1 pack of 500 ml, 500 ml (1 pack) left.",
        )
        self.call(message_update(update_id=3, text="- dish soap"))
        self.assertEqual(self.replies()[2], "✓ Dishwashing liquid: marked finished.")
        self.assertEqual(store.get_item("dish-soap")["status"], "out")

    def test_stocktake_sets_the_count_like_have(self):
        self.call(message_update(update_id=1, text="/add toilet paper 9x10"))
        self.call(message_update(update_id=2, text="/stocktake toilet paper 4"))
        self.assertEqual(
            self.replies()[1],
            "✓ Toilet paper: counted 4 packs × 10 rolls (40 rolls) in stock.",
        )
        self.assertEqual(store.get_item("toilet-paper")["stock_est"], 40)
        event = store.list_events("toilet-paper")[-1]
        self.assertEqual(
            (event.action, event.raw_text),
            ("stock_count", "/stocktake toilet paper 4"),
        )
        # The same as the word it stands for.
        self.call(message_update(update_id=3, text="have toilet paper 4"))
        self.assertEqual(self.replies()[2], self.replies()[1])

    def test_stocktake_without_a_pack_size_asks_instead_of_guessing(self):
        self.call(message_update(text="/stocktake toilet paper 4"))
        self.assertEqual(
            self.replies(),
            [
                "How many in each pack of Toilet paper? Resend like: have toilet paper 4x10rolls — "
                "or write 4rolls if you mean single rolls."
            ],
        )

    def test_command_with_nothing_after_it_says_how_to_use_it(self):
        for update_id, text in enumerate(
            ["/add", "/used", "/bought@bettynuffbot", "/stocktake"]
        ):
            self.call(message_update(update_id=update_id, text=text))
        self.assertEqual(self.replies(), [replies.ENTRY_COMMAND_USAGE] * 4)
        self.assertEqual(self.table.keys("EVT#"), [])

    def test_command_that_cannot_be_read_gets_the_format_hint(self):
        self.call(message_update(text="/add 2 3"))
        self.assertEqual(self.replies(), [replies.FORMAT_HINT])

    def test_more_lines_can_follow_in_the_same_message(self):
        self.call(
            message_update(
                text="/add toilet paper 1x10\n- dish soap\n+ toilet paper 1x10"
            )
        )
        self.assertEqual(
            self.replies(),
            [
                "✓ Toilet paper: bought 1 pack of 10 rolls.\n✓ Dishwashing liquid: marked finished.\n"
                "✓ Toilet paper: bought 1 pack of 10 rolls."
            ],
        )

    def test_other_commands_are_not_taken_for_entries(self):
        self.call(message_update(update_id=1, text="/listbrands"))
        self.call(message_update(update_id=2, text="/address 5 rice road"))
        self.assertEqual(self.replies(), [replies.NO_BRANDS])
        self.assertEqual(self.table.keys("EVT#"), [])


class NoKeywordTest(HandlerTestCase):
    """A line with no keyword is still a purchase if it has a price and an item known by exactly that name."""

    def setUp(self):
        super().setUp()
        self.add_item("facial-masks", "Facial masks", "piece")

    def test_known_item_with_a_price_is_read_as_bought_without_ai(self):
        self.call(message_update(text="facial masks 5 pcs 1.86 from taobao"))
        self.assertEqual(
            self.replies(),
            [
                "✓ Facial masks: bought 5 pieces for $1.86 at Taobao ($0.37/piece). First price recorded."
            ],
        )
        (event,) = store.list_events("facial-masks")
        self.assertEqual(
            (event.parse_path, event.raw_text),
            ("structured", "facial masks 5 pcs 1.86 from taobao"),
        )
        self.assertEqual(self.stats(), {"lines_structured": 1})
        self.parse_free_text.assert_not_called()

    def test_facial_masks_are_not_read_as_face_masks(self):
        # Only Face masks is tracked here: "facial masks" is a different product, so code doesn't match it.
        self.table.rows.clear()
        self.add_item("face-masks", "Face masks", "piece")
        self.parse_free_text.side_effect = None
        self.parse_free_text.return_value = calls.Parsed([], None)
        self.call(message_update(text="facial masks 5 pcs 1.86 from taobao"))
        self.parse_free_text.assert_called_once()
        self.assertEqual(self.table.keys("EVT#"), [])

    def test_unknown_item_goes_to_the_free_text_fallback_instead(self):
        self.parse_free_text.side_effect = None
        self.parse_free_text.return_value = calls.Parsed([], None)
        self.call(message_update(text="hand masks 10 pcs 1.45 from taobao"))
        self.parse_free_text.assert_called_once()
        self.match_item.assert_not_called()

    def test_taught_brand_in_front_of_a_known_item_is_still_a_purchase(self):
        store.save_brand("kans", "kans", "Mei")
        self.call(message_update(text="Kans facial masks 5 pcs 1.86 from taobao"))
        self.assertEqual(
            self.replies(),
            [
                "✓ Facial masks: bought 5 pieces for $1.86 at Taobao ($0.37/piece). First price recorded."
            ],
        )
        self.assertEqual(store.list_events("facial-masks")[0].brand, "kans")
        self.parse_free_text.assert_not_called()

    def test_known_item_without_a_price_is_not_assumed_to_be_a_purchase(self):
        self.parse_free_text.side_effect = None
        self.parse_free_text.return_value = calls.Parsed([], None)
        self.call(message_update(text="facial masks 5 pcs"))
        self.assertEqual(self.table.keys("EVT#"), [])
        self.parse_free_text.assert_called_once()


def free_event(
    action="bought", item_id=None, item_name="Toilet paper", base_unit="roll", **fields
):
    """An event shaped like calls.normalise_free_text() output."""
    return calls.FreeTextEvent(
        action=action,
        item_id=item_id,
        item_name=item_name,
        base_unit=base_unit,
        **fields,
    )


class FreeTextRouteTest(HandlerTestCase):
    FREE_TEXT = "bought 2 packs toilet paper 10 rolls each $12.90 fairprice"

    def setUp(self):
        super().setUp()
        self.add_item("toilet-paper", "Toilet paper", "roll")
        self.add_item("rice", "Rice", "g")
        self.add_item("face-masks", "Face masks", "piece")

    def ai_reads(self, *events, clarify=None):
        self.parse_free_text.side_effect = None
        self.parse_free_text.return_value = calls.Parsed(
            list(events), clarify, {"input_tokens": 1500, "output_tokens": 80}
        )

    def test_free_text_gives_the_same_reply_and_event_as_the_format(self):
        self.ai_reads(
            free_event(
                item_id="toilet-paper",
                item_name="toilet paper",
                total_price=12.9,
                store="FairPrice",
                quantity_text="2 packs toilet paper 10 rolls each",
            )
        )
        self.call(message_update(update_id=1, text=self.FREE_TEXT))
        self.call(
            message_update(update_id=2, text="+ toilet paper 2x10 $12.90 @fairprice")
        )
        said, typed = self.replies()
        self.assertEqual(
            said,
            "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls) for $12.90 at FairPrice ($0.65/roll). First price recorded.",
        )
        self.assertEqual(
            typed,
            "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls) for $12.90 at FairPrice ($0.65/roll). 🔥 As good as your best: $0.65/roll at FairPrice.",
        )
        first, second = store.list_events("toilet-paper")
        self.assertEqual(
            (first.parse_path, second.parse_path), ("ai_full", "structured")
        )
        self.assertEqual(
            (first.qty, first.unit_price, first.store),
            (second.qty, second.unit_price, second.store),
        )
        self.assertEqual(self.stats(), {"ai_full_calls": 1, "lines_structured": 1})
        self.match_item.assert_not_called()

    def test_a_brand_the_bot_knows_is_kept_even_when_the_model_misses_it(self):
        self.add_item("shampoo", "Shampoo", "ml", brands=["na"])
        self.add_item(
            "conditioner",
            "Conditioner",
            "ml",
            pack_size=500,
            pack_size_set_at="2026-10-01T00:00:00Z",
        )
        self.ai_reads(
            free_event(
                action="stock_count",
                item_id="conditioner",
                item_name="Conditioner",
                base_unit="ml",
                quantity_text="2 bottles",
            )
        )
        self.call(message_update(text="I have 2 bottles of na hair conditioner"))
        (event,) = store.list_events("conditioner")
        self.assertEqual((event.brand, event.qty), ("na", 1000))
        self.assertEqual(
            self.parse_free_text.call_args.args[4], []
        )  # taught brands; the item's are added in the prompt

    def test_fallback_gets_the_text_sender_items_and_singapore_date(self):
        self.ai_reads()
        # 2026-10-09 16:30 UTC is already 10 October in Singapore.
        self.call(message_update(text="rice finish already", date=1791563400))
        text, sender_name, items, today, brands = self.parse_free_text.call_args.args
        self.assertEqual((text, sender_name), ("rice finish already", "Mei"))
        self.assertEqual(
            [item["item_id"] for item in items], ["face-masks", "rice", "toilet-paper"]
        )
        self.assertEqual(today.isoformat(), "2026-10-10")
        self.assertEqual(brands, [])  # none taught with /brand

    def test_store_comes_from_the_message_not_from_the_model(self):
        # The model answers Shopee; the message says Taobao.
        self.ai_reads(
            free_event(
                item_id="face-masks",
                item_name="face masks",
                base_unit="piece",
                quantity_text="5 pcs",
                total_price=1.86,
                store="Shopee",
            )
        )
        self.call(message_update(text="got Face Masks 5 pcs for $1.86 from Taobao"))
        self.assertEqual(
            self.replies(),
            [
                "✓ Face masks: bought 5 pieces for $1.86 at Taobao ($0.37/piece). First price recorded."
            ],
        )
        self.assertEqual(store.list_events("face-masks")[0].store, "Taobao")

    def test_numbers_the_model_made_up_are_dropped_and_said(self):
        self.ai_reads(
            free_event(
                item_id="face-masks",
                item_name="face masks",
                base_unit="piece",
                quantity_text="10 pcs",
                total_price=14.5,
                store="Lazada",
            )
        )
        self.call(message_update(text="got face masks, 10 pcs"))
        self.assertEqual(
            self.replies(),
            ["✓ Face masks: bought 10 pieces. (Didn't catch the store or price.)"],
        )

    def test_models_guess_at_the_item_gets_the_confirmation_buttons(self):
        self.ai_reads(
            free_event(
                item_id="face-masks",
                item_name="HAND masks",
                base_unit="piece",
                quantity_text="10 pcs",
                total_price=1.45,
                store="Taobao",
            )
        )
        self.call(
            message_update(update_id=4, text="HAND masks 10 pcs $1.45 from Taobao")
        )
        self.send_message.assert_called_once_with(
            GROUP_CHAT,
            '✓ Face masks: bought 10 pieces for $1.45 at Taobao ($0.14/piece). First price recorded. (Read "HAND masks" as Face masks.)',
            reply_to=MESSAGE_ID,
            buttons=[
                [("Same item", "m:same:4:0"), ("New item: Hand masks", "m:new:4:0")]
            ],
        )

    def test_switched_off_the_same_message_gets_the_hint_and_no_ai_call(self):
        with mock.patch.dict(os.environ, {"FREE_TEXT_AI": "off"}):
            self.call(message_update(update_id=1, text=self.FREE_TEXT))
            self.call(message_update(update_id=2, text="rice finish already"))
        self.assertEqual(self.replies(), [replies.FORMAT_HINT, replies.FORMAT_HINT])
        self.parse_free_text.assert_not_called()
        self.assertEqual(self.stats(), {"lines_rejected": 2})
        self.assertEqual(self.table.keys("EVT#"), [])

    def test_chat_that_only_looked_like_a_log_stays_silent(self):
        self.ai_reads()
        self.call(message_update(text="see you at 7"))
        self.send_message.assert_not_called()
        self.assertEqual(self.stats(), {"ai_full_calls": 1})

    def test_format_attempt_the_ai_cannot_read_either_gets_the_hint(self):
        self.ai_reads()
        self.call(message_update(text="+ rice 2 3"))
        self.assertEqual(self.replies(), [replies.FORMAT_HINT])
        self.assertEqual(self.stats(), {"ai_full_calls": 1, "lines_rejected": 1})

    def test_clarifying_question_is_sent(self):
        self.ai_reads(clarify="Which soap did you finish?")
        self.call(message_update(text="the big bottle of soap is finished"))
        self.assertEqual(self.replies(), ["Which soap did you finish?"])
        self.assertEqual(self.table.keys("EVT#"), [])

    def test_one_total_for_several_items_goes_on_none_of_them_and_the_reply_says_so(
        self,
    ):
        # The model puts the whole bill on the first item.
        self.ai_reads(
            free_event(
                item_id="toilet-paper",
                item_name="toilet paper",
                quantity_text="10 rolls",
                total_price=31.4,
                store="ntuc",
            ),
            free_event(
                item_id="face-masks",
                item_name="face masks",
                base_unit="piece",
                quantity_text="50 pcs",
                store="ntuc",
            ),
        )
        self.call(
            message_update(
                text="ntuc run: toilet paper 10 rolls and face masks 50 pcs, $31.40 total"
            )
        )
        self.assertEqual(
            self.replies(),
            [
                "\n".join(
                    [
                        "✓ Toilet paper: bought 10 rolls at FairPrice.",
                        "✓ Face masks: bought 50 pieces at FairPrice.",
                        "$31.40 covers several items, so I haven't recorded it as the price of any one. "
                        "Send an item with its own price to record it.",
                    ]
                )
            ],
        )
        self.assertIsNone(store.list_events("toilet-paper")[0].total_price)

    def test_a_bare_number_in_a_sentence_is_asked_about_and_nothing_is_recorded(self):
        self.add_item(
            "eggs",
            "Eggs",
            "piece",
            pack_size=10,
            pack_size_set_at="2026-10-01T00:00:00Z",
        )
        self.ai_reads(
            free_event(
                item_id="eggs",
                item_name="eggs",
                base_unit="piece",
                quantity_text="30 eggs",
            )
        )
        self.call(message_update(update_id=1, text="got 30 eggs"))
        self.assertEqual(
            self.replies(),
            [
                "Is that 30 pieces of Eggs, or 30 packs? Resend like: + eggs 30pcs — "
                "or write 30 packs if you mean packs of 10 pieces."
            ],
        )
        self.assertEqual(self.table.keys("EVT#"), [])
        self.assertEqual(self.stats(), {"ai_full_calls": 1, "lines_rejected": 1})
        # Typed in the format, a bare number is packs, as /help says.
        self.call(message_update(update_id=2, text="+ eggs 30"))
        self.assertEqual(
            self.replies()[1], "✓ Eggs: bought 30 packs × 10 pieces (300 pieces)."
        )

    def test_free_text_lines_share_one_call_and_format_lines_skip_it(self):
        self.ai_reads(
            free_event("finished", item_id="rice", item_name="rice", base_unit="g")
        )
        self.call(
            message_update(
                text="+ toilet paper 2x10\nrice finish already\nlol\nalso the eggs, 30 for $6"
            )
        )
        self.parse_free_text.assert_called_once()
        self.assertEqual(
            self.parse_free_text.call_args.args[0],
            "rice finish already\nalso the eggs, 30 for $6",
        )
        self.assertEqual(
            self.replies(),
            [
                "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls).\n✓ Rice: marked finished."
            ],
        )
        self.assertEqual(self.stats(), {"lines_structured": 1, "ai_full_calls": 1})

    def test_fallback_failure_keeps_the_format_lines(self):
        self.parse_free_text.side_effect = claude_api.ClaudeError(
            "HTTP 529 overloaded_error"
        )
        response = self.call(
            message_update(text="+ toilet paper 2x10\nrice finish already")
        )
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(
            self.replies(),
            [
                "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls).\n"
                + replies.FREE_TEXT_FAILED
            ],
        )
        self.assertEqual(self.stats(), {"lines_structured": 1})

    def test_free_text_is_on_unless_switched_off(self):
        for value, expected in (
            ("on", True),
            ("off", False),
            (" OFF ", False),
            ("", True),
        ):
            with mock.patch.dict(os.environ, {"FREE_TEXT_AI": value}):
                self.assertIs(settings.get().free_text_ai, expected)
        with mock.patch.dict(os.environ):
            os.environ.pop("FREE_TEXT_AI", None)
            self.assertTrue(settings.get().free_text_ai)


class DateRouteTest(HandlerTestCase):
    """The date on a line, from the message to the reply. Messages here were sent on 9 Oct 2026."""

    def setUp(self):
        super().setUp()
        self.add_item("toilet-paper", "Toilet paper", "roll", pack_size=10)
        patch = mock.patch.object(calls, "parse_free_text")
        self.parse_free_text = patch.start()
        self.addCleanup(patch.stop)

    def test_add_with_a_date(self):
        self.call(
            message_update(
                text="/add toilet paper 2x10 $12.90 @fairprice on 15/09/2026"
            )
        )
        self.assertIn("on Tue 15 Sep 2026", self.replies()[0])
        self.assertEqual(
            store.list_events("toilet-paper")[0].at, "2026-09-15T04:00:00Z"
        )
        self.parse_free_text.assert_not_called()

    def test_a_date_outside_the_format_gets_the_date_hint_and_no_ai_call(self):
        self.call(message_update(text="/add toilet paper 2x10 $12.90 15/9"))
        self.assertEqual(self.replies(), [replies.DATE_HINT])
        self.assertEqual(store.list_events("toilet-paper"), [])
        self.assertEqual(self.stats(), {"lines_rejected": 1})
        self.parse_free_text.assert_not_called()

    def test_other_lines_are_still_recorded_and_the_hint_is_added(self):
        self.call(
            message_update(text="+ toilet paper 1x10\n+ toilet paper 2x10 on 15 sep")
        )
        said = self.replies()[0]
        self.assertIn("bought 1 pack of 10 rolls", said)
        self.assertTrue(said.endswith(replies.DATE_HINT))
        self.assertEqual(len(store.list_events("toilet-paper")), 1)

    def test_a_line_with_no_keyword_can_carry_a_date_with_no_ai_call(self):
        self.call(message_update(text="toilet paper 2x10 12.90 on 15/09/2026"))
        self.assertEqual(
            store.list_events("toilet-paper")[0].at, "2026-09-15T04:00:00Z"
        )
        self.parse_free_text.assert_not_called()

    def test_chat_that_mentions_a_date_stays_silent(self):
        self.parse_free_text.return_value = calls.Parsed(
            [], None, {"input_tokens": 1, "output_tokens": 1}
        )
        self.call(message_update(text="see you on 15 sep"))
        self.assertEqual(self.replies(), [])


class ButtonRouteTest(HandlerTestCase):
    def setUp(self):
        super().setUp()
        patches = [
            mock.patch.object(handler.telegram_api, "answer_callback_query"),
            mock.patch.object(handler.telegram_api, "edit_buttons"),
        ]
        self.answer, self.edit = (patch.start() for patch in patches)
        for patch in patches:
            self.addCleanup(patch.stop)
        self.add_item("face-masks", "Face masks", "piece")
        self.match_item.side_effect = None
        self.match_item.return_value = calls.ItemMatch(
            "face-masks", "Face masks", "piece"
        )
        self.call(
            message_update(update_id=5, text="+ hand masks 10 pcs $1.45 from taobao")
        )
        self.rows = self.send_message.call_args.kwargs["buttons"]

    def tap(self, data, update_id=6, chat_id=GROUP_CHAT):
        keyboard = [
            [{"text": label, "callback_data": value} for label, value in row]
            for row in self.rows
        ]
        return self.call(
            {
                "update_id": update_id,
                "callback_query": {
                    "id": "cb1",
                    "data": data,
                    "from": {"id": 43, "first_name": "Jun"},
                    "message": {
                        "message_id": 77,
                        "chat": {"id": chat_id},
                        "reply_markup": {"inline_keyboard": keyboard},
                    },
                },
            }
        )

    def test_new_item_tap_moves_the_entry_and_clears_the_buttons(self):
        response = self.tap("m:new:5:0")
        self.assertEqual(response["statusCode"], 200)
        self.answer.assert_called_once_with("cb1", "Made a new item: Hand masks")
        self.edit.assert_called_once_with(GROUP_CHAT, 77, [])
        self.assertEqual(store.list_events("hand-masks")[0].store, "Taobao")
        self.assertEqual(store.list_events("face-masks"), [])

    def test_same_item_tap_then_the_phrase_needs_no_ai_and_no_buttons(self):
        self.tap("m:same:5:0")
        self.answer.assert_called_once_with("cb1", "Saved: 'hand masks' = Face masks")
        self.match_item.side_effect = no_ai
        self.send_message.reset_mock()
        self.call(message_update(update_id=7, text="+ hand masks 2pcs"))
        self.send_message.assert_called_once_with(
            GROUP_CHAT, "✓ Face masks: bought 2 pieces.", reply_to=MESSAGE_ID
        )

    def test_same_tap_delivered_twice_is_acted_on_once(self):
        self.tap("m:new:5:0", update_id=6)
        self.tap("m:new:5:0", update_id=6)
        self.answer.assert_called_once()

    def test_tap_from_another_chat_is_ignored(self):
        self.tap("m:new:5:0", chat_id=OTHER_CHAT)
        self.answer.assert_not_called()
        self.assertEqual(len(store.list_events("face-masks")), 1)

    def test_failure_still_answers_the_tap(self):
        with mock.patch.object(
            handler.buttons.apply,
            "split_into_new_item",
            side_effect=RuntimeError("boom"),
        ):
            response = self.tap("m:new:5:0")
        self.assertEqual(response["statusCode"], 200)
        self.answer.assert_called_once_with("cb1", replies.BUTTON_FAILED)

    def test_a_tap_that_fails_can_be_tapped_again(self):
        with mock.patch.object(
            handler.buttons.apply,
            "split_into_new_item",
            side_effect=RuntimeError("boom"),
        ):
            self.tap("m:new:5:0", update_id=6)
        # The match is still waiting, so the "try again" in the answer is true.
        self.assertIsNotNone(store.get_pending("5", "0"))
        self.tap("m:new:5:0", update_id=7)
        self.assertEqual(
            self.answer.call_args.args, ("cb1", "Made a new item: Hand masks")
        )
        self.assertEqual(len(store.list_events("hand-masks")), 1)
        self.assertIsNone(store.get_pending("5", "0"))


class ChatterTest(HandlerTestCase):
    def test_chatter_gets_no_reply_and_no_ai_call(self):
        self.add_item("rice", "Rice", "g")
        for update_id, text in enumerate(
            [
                "ok thanks",
                "done",
                "??",
                "finished",
                "haha\nsee you later",
                "the price is crazy",
            ]
        ):
            self.call(message_update(update_id=update_id, text=text))
        self.send_message.assert_not_called()
        self.match_item.assert_not_called()
        self.parse_free_text.assert_not_called()
        self.assertEqual(self.table.keys("EVT#") + self.table.keys("STATS"), [])


class ExpiryRouteTest(HandlerTestCase):
    def setUp(self):
        super().setUp()
        self.add_item("toilet-paper", "Toilet paper", "roll", pack_size=10)

    def test_an_expiry_word_with_no_date_gets_the_expiry_hint(self):
        self.call(
            message_update(
                text="+ toilet paper 1x10 exp soon\n+ toilet paper 2x10 exp 12/27"
            )
        )
        said = self.replies()[0]
        self.assertEqual(
            said.splitlines(),
            [
                "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls), expires 1 Dec 2027.",
                replies.EXPIRY_HINT,
            ],
        )
        self.assertEqual(self.stats(), {"lines_structured": 1, "lines_rejected": 1})


class NoPriceRouteTest(HandlerTestCase):
    def setUp(self):
        super().setUp()
        self.add_item("toilet-paper", "Toilet paper", "roll", pack_size=10)

    def test_bought_without_a_price_gets_the_hint_and_the_other_lines_are_kept(self):
        self.call(message_update(text="/bought toilet paper 2x10\n+ toilet paper 1x10"))
        self.assertEqual(
            self.replies()[0].splitlines(),
            ["✓ Toilet paper: bought 1 pack of 10 rolls.", replies.NO_PRICE_HINT],
        )
        self.assertEqual(self.stats(), {"lines_structured": 1, "lines_rejected": 1})


class CurrencyHandlerTest(HandlerTestCase):
    """Prices in other currencies through the webhook (PLAN.md §8.5)."""

    def setUp(self):
        super().setUp()
        self.add_item("rice", "Rice", "g")
        fetch = mock.patch.object(
            apply.rates,
            "fetch_rates",
            return_value={"MYR": {"rate": 3.1744, "date": "2026-10-09"}},
        )
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)

    def test_a_line_in_a_currency_that_isnt_tracked_records_nothing_and_says_so(self):
        self.call(
            message_update(text="+ rice 5kg JPY500\n+ rice 5kg RM18 ($5.70) @lotus")
        )
        self.assertEqual(
            self.replies(),
            [
                "\n".join(
                    [
                        "✓ Rice: bought 5 kg for RM18.00 ($5.70) at Lotus (RM0.36/100 g). First MYR price recorded. "
                        "In SGD: $0.11/100 g. No SGD price to compare with yet. Rate RM1 = $0.317, from your two prices.",
                        replies.untracked_currency("JPY"),
                    ]
                )
            ],
        )
        self.assertEqual(len(store.list_events("rice")), 1)
        self.assertEqual(self.stats()["lines_rejected"], 1)
        self.fetch.assert_not_called()

    def test_a_purchase_written_without_a_keyword_can_be_foreign_too(self):
        self.call(message_update(text="rice 5kg RM 18 @lotus"))
        (event,) = store.list_events("rice")
        self.assertEqual(
            (event.currency, event.total_price, event.total_price_home),
            ("MYR", 18, 5.67),
        )
        self.parse_free_text.assert_not_called()


if __name__ == "__main__":
    unittest.main()
