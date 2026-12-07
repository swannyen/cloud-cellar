"""Reply formatting tests."""

import unittest

import fakes  # noqa: F401  (puts src/ on sys.path)

import pricing
import replies
import structured

TP = {"item_id": "toilet-paper", "name": "Toilet paper", "base_unit": "roll"}
RICE = {"item_id": "rice", "name": "Rice", "base_unit": "g"}
SOAP = {"item_id": "dish-soap", "name": "Dishwashing liquid", "base_unit": "ml"}
MASKS = {"item_id": "face-masks", "name": "Face masks", "base_unit": "piece"}
FACIALS = {
    "item_id": "facial-masks",
    "name": "Facial masks",
    "base_unit": "piece",
}  # skincare: not Face masks


def ev(action="bought", **fields):
    event = {
        "action": action,
        "qty": None,
        "packs": None,
        "units_per_pack": None,
        "total_price": None,
        "unit_price": None,
        "store": None,
        "brand": None,
    }
    event.update(fields)
    return event


class EventLineTest(unittest.TestCase):
    def test_the_plan_examples(self):
        self.assertEqual(
            replies.event_line(
                MASKS, ev(qty=2, total_price=1.96, unit_price=0.98, store="Taobao")
            ),
            "✓ Face masks: bought 2 pieces for $1.96 at Taobao ($0.98/piece).",
        )
        event = ev(
            qty=20,
            packs=2,
            units_per_pack=10,
            total_price=12.9,
            unit_price=0.645,
            store="FairPrice",
        )
        self.assertEqual(
            replies.event_line(TP, event),
            "✓ Toilet paper: bought 2 packs × 10 rolls (20 rolls) for $12.90 at FairPrice ($0.65/roll).",
        )

    def test_every_amount_states_the_total_in_the_base_unit(self):
        cases = [
            (TP, ev(qty=10), "bought 10 rolls"),
            (TP, ev(qty=1), "bought 1 roll"),
            (TP, ev(qty=10, packs=1), "bought 1 pack of 10 rolls"),
            (TP, ev(qty=30, packs=3), "bought 3 packs × 10 rolls (30 rolls)"),
            (RICE, ev(qty=5000), "bought 5 kg"),
            (
                RICE,
                ev(qty=10000, packs=2, units_per_pack=5000),
                "bought 2 packs × 5 kg (10 kg)",
            ),
            (SOAP, ev(qty=750), "bought 750 ml"),
            (SOAP, ev(qty=250, packs=0.5), "bought 0.5 packs × 500 ml (250 ml)"),
        ]
        for item, event, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(replies.summary(item, event), expected)

    def test_price_per_100g_for_weights(self):
        event = ev(qty=5000, total_price=13.5, unit_price=0.0027, store="Sheng Siong")
        self.assertEqual(
            replies.event_line(RICE, event),
            "✓ Rice: bought 5 kg for $13.50 at Sheng Siong ($0.27/100 g).",
        )

    def test_new_item_is_flagged(self):
        self.assertEqual(
            replies.event_line(TP, ev(qty=10), created=True),
            "✓ Toilet paper (new item): bought 10 rolls.",
        )

    def test_guessed_match_is_said_plainly(self):
        self.assertEqual(
            replies.event_line(MASKS, ev(qty=10), read_from="hand masks"),
            '✓ Face masks: bought 10 pieces. (Read "hand masks" as Face masks.)',
        )

    def test_facts_the_ai_gave_that_were_not_in_the_message_are_named(self):
        self.assertEqual(
            replies.event_line(MASKS, ev(qty=10), missed=("store",)),
            "✓ Face masks: bought 10 pieces. (Didn't catch the store.)",
        )
        self.assertEqual(
            replies.event_line(
                MASKS, ev(qty=10), read_from="masks", missed=("store", "price")
            ),
            '✓ Face masks: bought 10 pieces. (Read "masks" as Face masks.) (Didn\'t catch the store or price.)',
        )

    def test_used_says_how_much_went_and_how_much_is_left(self):
        used = ev("used", qty=540, packs=90)
        pocket = {
            "item_id": "pocket-tissues",
            "name": "Pocket tissues",
            "base_unit": "piece",
            "pack_size": 6,
        }
        self.assertEqual(
            replies.event_line(dict(pocket, stock_est=540), used),
            "✓ Pocket tissues: used 90 packs × 6 pieces (540 pieces), 540 pieces (90 packs) left.",
        )
        self.assertEqual(
            replies.event_line(dict(pocket, stock_est=0), used),
            "✓ Pocket tissues: used 90 packs × 6 pieces (540 pieces), none left.",
        )
        # No stock figure to count down from: just what was used.
        self.assertEqual(
            replies.event_line(pocket, ev("used", qty=3)),
            "✓ Pocket tissues: used 3 pieces.",
        )
        self.assertEqual(
            replies.summary(pocket, used), "used 90 packs × 6 pieces (540 pieces)"
        )

    def test_status_events(self):
        self.assertEqual(
            replies.event_line(SOAP, ev("finished")),
            "✓ Dishwashing liquid: marked finished.",
        )
        self.assertEqual(
            replies.event_line(TP, ev("opened_last")),
            "✓ Toilet paper: marked as running low.",
        )
        self.assertEqual(
            replies.event_line(TP, ev("still_have")),
            "✓ Toilet paper: noted, still have plenty.",
        )
        self.assertEqual(
            replies.event_line(TP, ev("stock_count", qty=30, packs=3)),
            "✓ Toilet paper: counted 3 packs × 10 rolls (30 rolls) in stock.",
        )
        self.assertEqual(
            replies.event_line(RICE, ev("stock_count", qty=2500)),
            "✓ Rice: counted 2.5 kg in stock.",
        )

    def test_price_check_has_no_tick(self):
        event = ev(
            "price_check",
            qty=3000,
            total_price=8.95,
            unit_price=8.95 / 3000,
            store="Giant",
        )
        self.assertEqual(
            replies.event_line(RICE, event),
            "Rice: $8.95 for 3 kg = $0.30/100 g at Giant. Price noted.",
        )

    def test_events_from_before_quantities_were_stored_still_read_well(self):
        old = {
            "action": "bought",
            "packs": 2,
            "units_per_pack": 10,
            "total_price": 12.9,
            "unit_price": 0.645,
        }
        self.assertEqual(
            replies.summary(TP, old),
            "bought 2 packs × 10 rolls (20 rolls) for $12.90 ($0.65/roll)",
        )
        self.assertEqual(
            replies.summary(TP, {"action": "bought", "packs": 2}), "bought 2 packs"
        )
        self.assertEqual(
            replies.summary(dict(TP, pack_size=10), {"action": "bought", "packs": 2}),
            "bought 2 packs × 10 rolls (20 rolls)",
        )
        self.assertEqual(replies.summary(TP, {"action": "bought"}), "bought")

    def test_undo_confirmation_says_what_was_removed(self):
        self.assertEqual(
            replies.undone("Face masks", "bought 10 pieces"),
            "Undid: Face masks, bought 10 pieces.",
        )


class QuestionTest(unittest.TestCase):
    def entry(self, line):
        return structured.parse_line(line)

    def test_asking_for_the_pack_size_of_something_counted(self):
        self.assertEqual(
            replies.ask_pack_size(MASKS, self.entry("+ face masks 2 $1.96")),
            "How many in each pack of Face masks? Resend like: + face masks 2x5pcs $1.96 — "
            "or write 2pcs if you mean single pieces.",
        )
        self.assertIn(
            "Resend like: have toilet paper 3x10rolls — or write 3rolls if you mean single rolls.",
            replies.ask_pack_size(TP, self.entry("have Toilet Paper 3")),
        )
        self.assertIn(
            "Resend like: - toilet paper 2x10rolls — or write 2rolls if you mean single rolls.",
            replies.ask_pack_size(TP, self.entry("- toilet paper 2")),
        )

    def test_asking_for_the_pack_size_of_something_weighed_or_poured(self):
        self.assertEqual(
            replies.ask_pack_size(RICE, self.entry("+ rice $12")),
            "How much is in each pack of Rice? Resend like: + rice 1x5kg $12.00 — or write the total, like 5kg.",
        )
        self.assertIn(
            "? dish soap 2x1L $5.00",
            replies.ask_pack_size(SOAP, self.entry("? dish soap 2 btl $5")),
        )

    def test_the_example_keeps_the_store_so_a_resend_does_not_lose_it(self):
        text = replies.ask_pack_size(
            FACIALS, self.entry("bought 2 facial masks for 1.96 from Taobao")
        )
        self.assertIn("Resend like: + facial masks 2x5pcs $1.96 @Taobao — ", text)
        resent = structured.parse_line("+ facial masks 2x5pcs $1.96 @Taobao")
        self.assertEqual((resent["store"], resent["total_price"]), ("Taobao", 1.96))

    def test_the_example_keeps_the_brand(self):
        entry = dict(
            self.entry("bought 2 facial masks for 1.96 from Taobao"), brand="Kans"
        )
        self.assertIn(
            "Resend like: + kans facial masks 2x5pcs $1.96 @Taobao — ",
            replies.ask_pack_size(FACIALS, entry),
        )

    def test_the_question_says_which_item_a_guess_landed_on(self):
        text = replies.ask_pack_size(
            MASKS, self.entry("+ hand masks 2"), read_from="hand masks"
        )
        self.assertTrue(text.endswith('(Read "hand masks" as Face masks.)'))

    def test_asking_whether_a_bare_number_in_a_sentence_counts_packs(self):
        entry = {
            "action": "bought",
            "phrase": "Eggs",
            "quantity": {"kind": "packs", "packs": 30, "bare": True},
            "total_price": 6.8,
            "store": "FairPrice",
            "brand": None,
        }
        eggs = {
            "item_id": "eggs",
            "name": "Eggs",
            "base_unit": "piece",
            "pack_size": 10,
        }
        self.assertEqual(
            replies.ask_packs_or_units(eggs, entry),
            "Is that 30 pieces of Eggs, or 30 packs? Resend like: + eggs 30pcs $6.80 @FairPrice — "
            "or write 30 packs if you mean packs of 10 pieces.",
        )
        used = dict(
            entry,
            action="used",
            phrase="loo roll",
            quantity={"kind": "packs", "packs": 3, "bare": True},
            total_price=None,
            store=None,
        )
        text = replies.ask_packs_or_units(
            dict(TP, pack_size=10), used, read_from="loo roll"
        )
        self.assertEqual(
            text,
            "Is that 3 rolls of Toilet paper, or 3 packs? Resend like: - loo roll 3rolls — "
            'or write 3 packs if you mean packs of 10 rolls. (Read "loo roll" as Toilet paper.)',
        )

    def test_both_answers_to_that_question_are_read_by_the_format(self):
        self.assertEqual(
            structured.parse_line("+ eggs 30pcs $6.80 @FairPrice")["quantity"],
            {"kind": "amount", "amount": 30, "unit": "piece"},
        )
        self.assertEqual(
            structured.parse_line("+ eggs 30 packs $6.80 @FairPrice")["quantity"],
            {"kind": "packs", "packs": 30},
        )

    def test_a_total_for_several_items_is_explained(self):
        self.assertEqual(
            replies.shared_total([31.4]),
            "$31.40 covers several items, so I haven't recorded it as the price of any one. "
            "Send an item with its own price to record it.",
        )
        self.assertTrue(
            replies.shared_total([31.4, 7]).startswith(
                "$31.40 and $7.00 cover several items, so I haven't recorded them as the price of any one."
            )
        )

    def test_wrong_unit(self):
        self.assertEqual(
            replies.wrong_unit(MASKS),
            "Face masks are counted in pieces. Try 2pcs or 2x5pcs.",
        )
        self.assertEqual(
            replies.wrong_unit(RICE), "Rice is counted in grams. Try 2kg or 2x5kg."
        )
        self.assertEqual(
            replies.wrong_unit(SOAP),
            "Dishwashing liquid is counted in millilitres. Try 2L or 2x1L.",
        )


class FormattingTest(unittest.TestCase):
    def test_quantity(self):
        cases = [
            ((3000, "g"), "3 kg"),
            ((3600, "g"), "3.6 kg"),
            ((500, "g"), "500 g"),
            ((2000, "ml"), "2 L"),
            ((750, "ml"), "750 ml"),
            ((10, "roll"), "10 rolls"),
            ((1, "roll"), "1 roll"),
            ((30, "piece"), "30 pieces"),
            ((200, "sheet"), "200 sheets"),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(replies.quantity(*args), expected)

    def test_unit_price(self):
        self.assertEqual(replies.unit_price(0.645, "roll"), "$0.65/roll")
        self.assertEqual(replies.unit_price(0.004, "sheet"), "$0.004/sheet")
        self.assertEqual(replies.unit_price(0.0031, "g"), "$0.31/100 g")
        self.assertEqual(replies.unit_price(0.00295, "ml"), "$0.29/100 ml")


class FixedTextTest(unittest.TestCase):
    def test_help_has_an_example_for_every_action_and_lists_the_commands(self):
        for example in (
            "+ toilet paper 2x10 $12.90 @fairprice",
            "- dish soap",
            "- toilet paper 2",
            "low shampoo",
            "have rice 2x5kg",
            "? detergent 3kg $8.95 @shengsiong",
        ):
            self.assertIn(example, replies.HELP)
        for command in (
            "/listitems",
            "/list toilet paper",
            "/items",
            "/undo",
            "/alias",
            "/rename",
            "/set",
            "/unit",
            "/brand",
            "/listbrands",
            "/forget alias",
            "/forget brand",
            "/forget unit",
            "/forget store",
            "/stats",
            "/add",
            "/bought",
            "/used",
            "/stocktake",
        ):
            self.assertIn(command, replies.HELP)
        for rule in ("2pcs", "2x10rolls", "2pkt", "I ask instead of guessing"):
            self.assertIn(rule, replies.HELP)

    def test_help_names_every_keyword_the_parser_accepts(self):
        for word in [*structured.WORDS, *structured.COMMANDS]:
            with self.subTest(word=word):
                self.assertRegex(replies.HELP, rf"(^|[\s,(]){word}($|[\s,)])")

    def test_help_fits_in_one_telegram_message(self):
        self.assertLess(len(replies.HELP), 4096)

    def test_every_example_in_the_help_and_the_hint_really_parses(self):
        format_part = replies.HELP.split("Other ways to start a line:")[0]
        examples = [
            line.split(" — ")[0] for line in format_part.splitlines() if " — " in line
        ]
        examples.append(replies.FORMAT_HINT.split("Try: ")[1].split(" — ")[0])
        self.assertEqual(len(examples), 8)
        for example in examples:
            with self.subTest(example=example):
                self.assertIsInstance(structured.parse_line(example), dict)

    def test_usage_examples_are_real_commands(self):
        self.assertIn("/alias loo roll = toilet paper", replies.ALIAS_USAGE)
        self.assertIn("/set toilet paper pack 10", replies.SET_USAGE)
        self.assertIn("/unit sticks = pcs", replies.UNIT_USAGE)
        self.assertIn("/brand kans", replies.BRAND_USAGE)
        self.assertIn("/list toilet paper", replies.LIST_USAGE)
        self.assertIn("/rename dish soap = dishwashing liquid", replies.RENAME_USAGE)
        for example in (
            "/forget alias loo roll",
            "/forget brand kans",
            "/forget unit sticks",
            "/forget store giant",
        ):
            self.assertIn(example, replies.FORGET_USAGE)

    def test_format_hint_matches_the_plan(self):
        self.assertEqual(
            replies.FORMAT_HINT,
            "Didn't catch that. Try: + rice 5kg $12 @ntuc — or /help for all formats.",
        )

    def test_brands_list(self):
        self.assertEqual(replies.brands_list([]), replies.NO_BRANDS)
        brands = [
            ("kans", ["Sleeping masks", "Facial masks"]),
            ("Darlie", []),
            ("半亩花田", ["Body wash"]),
        ]
        self.assertEqual(
            replies.brands_list(brands),
            "\n".join(
                [
                    "Brands:",
                    "• Darlie — not on any entry yet",
                    "• kans — Facial masks, Sleeping masks",
                    "• 半亩花田 — Body wash",
                ]
            ),
        )

    def test_entry_command_usage_examples_really_parse(self):
        add, used, stocktake = replies.ENTRY_COMMAND_USAGE.removeprefix(
            "Use it like this: "
        ).split(" — or ")
        self.assertEqual(structured.parse_line(add)["action"], "bought")
        self.assertEqual(structured.parse_line(used)["action"], "used")
        self.assertEqual(structured.parse_line(stocktake)["action"], "stock_count")
        self.assertEqual(
            structured.parse_line(
                replies.NO_PRICE_HINT.split("like ")[1].split(" —")[0]
            )["action"],
            "bought",
        )

    def test_toasts(self):
        self.assertEqual(
            replies.alias_toast("hand masks", MASKS), "Saved: 'hand masks' = Face masks"
        )
        self.assertEqual(
            replies.new_item_toast({"name": "Hand masks"}),
            "Made a new item: Hand masks",
        )
        self.assertEqual(
            replies.TOO_OLD_TO_CHANGE, "Too old to change — use /alias or /undo"
        )

    def test_stats(self):
        counts = {
            "lines_structured": 40,
            "ai_match_calls": 3,
            "ai_full_calls": 2,
            "lines_rejected": 1,
        }
        self.assertEqual(
            replies.stats("2026-10", counts),
            "\n".join(
                [
                    "October 2026 so far:",
                    "• Lines read by the format: 40",
                    "• AI item matches: 3",
                    "• AI free-text fallbacks: 2",
                    "• Lines I couldn't read: 1",
                ]
            ),
        )


class CellarTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(replies.cellar([]), replies.NO_ITEMS)

    def test_items_are_grouped_by_how_they_are_doing_with_what_is_left(self):
        items = [
            dict(TP, status="ok", stock_est=20, pack_size=10),
            dict(MASKS, status="ok", stock_est=1200, pack_size=200),
            dict(FACIALS, status="ok", stock_est=17),
            dict(RICE, status="low", stock_est=1000, pack_size=5000),
            dict(SOAP, status="out", stock_est=0, pack_size=500),
            {"item_id": "soy-sauce", "name": "Soy sauce", "base_unit": "ml"},
        ]
        self.assertEqual(
            replies.cellar(items),
            "\n".join(
                [
                    "In the cellar:",
                    "• Face masks — 1200 pieces (6 packs)",
                    "• Facial masks — 17 pieces",
                    "• Toilet paper — 20 rolls (2 packs)",
                    "",
                    "Running low:",
                    "• Rice — 1 kg (0.2 packs)",
                    "",
                    "Out:",
                    "• Dishwashing liquid",
                    "",
                    "Not counted yet:",
                    "• Soy sauce",
                ]
            ),
        )

    def test_only_the_groups_that_have_items_are_shown(self):
        self.assertEqual(
            replies.cellar([dict(SOAP, status="out", stock_est=0)]),
            "Out:\n• Dishwashing liquid",
        )
        self.assertEqual(
            replies.cellar([dict(TP, status="ok")]), "In the cellar:\n• Toilet paper"
        )


class ItemDetailTest(unittest.TestCase):
    """The /list <item> reply."""

    BODY_WASH = {"item_id": "body-wash", "name": "Body wash", "base_unit": "ml"}

    def test_everything_known_about_an_item(self):
        item = dict(
            self.BODY_WASH,
            status="ok",
            stock_est=3400,
            pack_size=800,
            aliases=["shower gel", "bath gel"],
            brands=["Dettol", "Shokubutsu", "半亩花田"],
        )
        by_brand = [("Shokubutsu", 1800), ("半亩花田", 1200), (None, 400)]
        self.assertEqual(
            replies.item_detail(item, by_brand),
            "\n".join(
                [
                    "Body wash (body-wash)",
                    "Left: 3.4 L (4.25 packs)",
                    "Pack size: 800 ml",
                    "By brand, if what expires first is used first:",
                    "• Shokubutsu — 1.8 L",
                    "• 半亩花田 — 1.2 L",
                    "• no brand — 400 ml",
                    "Bought before: Dettol",
                    "Also called: shower gel, bath gel",
                ]
            ),
        )

    def test_an_item_nobody_has_counted(self):
        self.assertEqual(
            replies.item_detail(dict(TP, aliases=[]), []),
            "Toilet paper (toilet-paper)\nLeft: not counted yet",
        )
        self.assertEqual(
            replies.item_detail(dict(TP, status="ok", stock_est=None), []),
            "Toilet paper (toilet-paper)\nLeft: not counted yet",
        )

    def test_stock_without_a_pack_size_or_a_brand(self):
        self.assertEqual(
            replies.item_detail(dict(MASKS, status="ok", stock_est=17), [(None, 17)]),
            "Face masks (face-masks)\nLeft: 17 pieces\nBrand: not noted",
        )

    def test_low_and_out(self):
        low = dict(TP, status="low", stock_est=10, pack_size=10)
        self.assertEqual(
            replies.item_detail(low, [("Kleenex", 10)]).splitlines()[1],
            "Left: 10 rolls (1 pack), running low",
        )
        out = dict(TP, status="out", stock_est=0, pack_size=10, brands=["Kleenex"])
        self.assertEqual(
            replies.item_detail(out, []),
            "Toilet paper (toilet-paper)\nLeft: none\nPack size: 10 rolls\nBought before: Kleenex",
        )
        # "low rice" for something never counted.
        self.assertEqual(
            replies.item_detail(dict(RICE, status="low"), []),
            "Rice (rice)\nLeft: not counted yet, running low",
        )


class ForgetAndRenameTest(unittest.TestCase):
    def test_forgetting(self):
        self.assertEqual(
            replies.forgot_alias("loo roll", [TP]),
            'Forgot "loo roll". It used to mean Toilet paper.',
        )
        self.assertEqual(
            replies.forgot_alias("soap", [SOAP, {"name": "Hand soap"}]),
            'Forgot "soap". It used to mean Dishwashing liquid and Hand soap.',
        )
        self.assertEqual(
            replies.forgot_brand("kans", 0, []),
            'Forgot the brand "kans". It wasn\'t on any entry.',
        )
        self.assertEqual(
            replies.forgot_brand("kans", 1, ["Facial masks"]),
            'Forgot the brand "kans". It was on 1 entry (Facial masks). That entry stays, without the brand.',
        )
        self.assertEqual(
            replies.forgot_unit("sticks", "pcs"),
            'Forgot "sticks" as a unit word. It used to mean pcs.',
        )
        self.assertEqual(
            replies.forgot_store("Giant"),
            "Forgot the store Giant. Entries that name it keep it.",
        )
        self.assertEqual(
            replies.built_in("kg"), '"kg" is built in, so I can\'t forget it.'
        )

    def test_renaming(self):
        item = {"item_id": "facial-tissues", "name": "Home tissues"}
        self.assertEqual(
            replies.renamed("Facial tissues", item),
            'Renamed Facial tissues to Home tissues (ID still facial-tissues). "facial tissues" no longer '
            "means it. To keep that name too: /alias facial tissues = home tissues",
        )
        self.assertEqual(
            replies.renamed("Home Tissues", item, same_words=True),
            "Renamed Home Tissues to Home tissues (ID still facial-tissues).",
        )
        # The command the reply suggests is one the bot reads.
        self.assertIn(
            "/alias facial tissues = home tissues",
            replies.renamed("Facial tissues", item),
        )


class ItemsListTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(replies.items_list([]), replies.NO_ITEMS)

    def test_lists_ids_names_units_pack_sizes_and_stock_sorted_by_name(self):
        items = [
            dict(TP, status="ok", stock_est=25, pack_size=10),
            dict(SOAP, status="out", stock_est=0, pack_size=500),
            dict(RICE),
            dict(MASKS, status="low", stock_est=3),
        ]
        self.assertEqual(
            replies.items_list(items),
            "\n".join(
                [
                    "Tracked items:",
                    "dish-soap — Dishwashing liquid (ml, pack of 500 ml): out",
                    "face-masks — Face masks (piece): low, 3 pieces",
                    "rice — Rice (g)",
                    "toilet-paper — Toilet paper (roll, pack of 10 rolls): ok, 25 rolls (2.5 packs)",
                ]
            ),
        )


class PriceVerdictReplyTest(unittest.TestCase):
    BEST = {"unit_price": 0.58, "store": "Sheng Siong"}

    def verdict(self, kind, price=0.65, usual=0.7, best=None):
        return {"kind": kind, "price": price, "best": best or self.BEST, "usual": usual}

    def test_first_price(self):
        self.assertEqual(
            replies.price_verdict({"kind": pricing.FIRST, "price": 0.65}, "roll"),
            "First price recorded.",
        )

    def test_a_new_low_says_what_it_beat(self):
        self.assertEqual(
            replies.price_verdict(self.verdict(pricing.BEST, price=0.5), "roll"),
            "🔥 Best price yet. It was $0.58/roll at Sheng Siong.",
        )

    def test_matching_or_nearly_matching_the_best_is_not_called_a_new_low(self):
        for price in (0.58, 0.59):
            self.assertEqual(
                replies.price_verdict(self.verdict(pricing.BEST, price=price), "roll"),
                "🔥 As good as your best: $0.58/roll at Sheng Siong.",
            )

    def test_good(self):
        self.assertEqual(
            replies.price_verdict(self.verdict(pricing.GOOD), "roll"),
            "Good price. Best seen: $0.58/roll at Sheng Siong.",
        )

    def test_above_usual_says_what_usual_is(self):
        self.assertEqual(
            replies.price_verdict(self.verdict(pricing.ABOVE), "roll"),
            "Above usual (usually $0.70/roll). Best seen: $0.58/roll at Sheng Siong.",
        )

    def test_typical(self):
        self.assertEqual(
            replies.price_verdict(self.verdict(pricing.TYPICAL), "roll"),
            "Typical price. Best seen: $0.58/roll at Sheng Siong.",
        )

    def test_a_best_price_with_no_store_names_none(self):
        verdict = self.verdict(
            pricing.TYPICAL, best={"unit_price": 0.58, "store": None}
        )
        self.assertEqual(
            replies.price_verdict(verdict, "roll"),
            "Typical price. Best seen: $0.58/roll.",
        )

    def test_weights_and_volumes_are_per_100(self):
        verdict = self.verdict(
            pricing.TYPICAL, best={"unit_price": 0.0027, "store": "FairPrice"}
        )
        self.assertEqual(
            replies.price_verdict(verdict, "g"),
            "Typical price. Best seen: $0.27/100 g at FairPrice.",
        )

    def test_the_verdict_goes_after_the_entry_and_before_the_notes(self):
        event = ev(qty=2, total_price=1.96, unit_price=0.98, store="Taobao")
        line = replies.event_line(
            MASKS,
            event,
            read_from="mask",
            missed=("store",),
            verdict=self.verdict(pricing.TYPICAL),
        )
        self.assertEqual(
            line,
            "✓ Face masks: bought 2 pieces for $1.96 at Taobao ($0.98/piece). Typical price. "
            'Best seen: $0.58/piece at Sheng Siong. (Read "mask" as Face masks.) '
            "(Didn't catch the store.)",
        )

    def test_a_price_check_keeps_its_price_noted_wording(self):
        event = ev(
            "price_check",
            qty=3000,
            total_price=8.95,
            unit_price=0.002983,
            store="Giant",
        )
        verdict = self.verdict(
            pricing.ABOVE,
            best={"unit_price": 0.0024, "store": "FairPrice"},
            usual=0.0025,
        )
        self.assertEqual(
            replies.event_line(RICE, event, verdict=verdict),
            "Rice: $8.95 for 3 kg = $0.30/100 g at Giant. Price noted. "
            "Above usual (usually $0.25/100 g). Best seen: $0.24/100 g at FairPrice.",
        )


class CurrencyReplyTest(unittest.TestCase):
    """Prices in other currencies (PLAN.md §8.5)."""

    BEST_MYR = {"unit_price": 0.0033, "store": "Lotus's"}
    BEST_SGD = {"unit_price": 0.0024, "store": "FairPrice"}

    def test_a_foreign_verdict_names_its_currency(self):
        def verdict(kind, price=0.0036):
            return replies.price_verdict(
                {"kind": kind, "price": price, "best": self.BEST_MYR, "usual": 0.0035},
                "g",
                "MYR",
            )

        self.assertEqual(
            replies.price_verdict({"kind": pricing.FIRST, "price": 0.0036}, "g", "MYR"),
            "First MYR price recorded.",
        )
        self.assertEqual(
            verdict(pricing.BEST, 0.003),
            "🔥 Best MYR price yet. It was RM0.33/100 g at Lotus's.",
        )
        self.assertEqual(
            verdict(pricing.BEST, 0.0033),
            "🔥 As good as your best MYR price: RM0.33/100 g at Lotus's.",
        )
        self.assertEqual(
            verdict(pricing.GOOD), "Good MYR price. Best seen: RM0.33/100 g at Lotus's."
        )
        self.assertEqual(
            verdict(pricing.ABOVE),
            "Above usual for MYR (usually RM0.35/100 g). Best seen: RM0.33/100 g at Lotus's.",
        )
        self.assertEqual(
            verdict(pricing.TYPICAL),
            "Typical MYR price. Best seen: RM0.33/100 g at Lotus's.",
        )

    def test_the_sgd_line(self):
        def line(value):
            return replies.home_line(
                {"unit_price_home": value, "best": self.BEST_SGD}, "g"
            )

        self.assertEqual(
            line(0.001),
            "In SGD: $0.10/100 g, less than half your best SGD price ($0.24/100 g at FairPrice).",
        )
        self.assertEqual(
            line(0.0018),
            "In SGD: $0.18/100 g, 25% below your best SGD price ($0.24/100 g at FairPrice).",
        )
        self.assertEqual(
            line(0.00245),
            "In SGD: $0.24/100 g, about the same as your best SGD price ($0.24/100 g at FairPrice).",
        )
        self.assertEqual(
            line(0.0030),
            "In SGD: $0.30/100 g, 25% above your best SGD price ($0.24/100 g at FairPrice).",
        )
        self.assertEqual(
            line(0.006),
            "In SGD: $0.60/100 g, more than twice your best SGD price ($0.24/100 g at FairPrice).",
        )
        self.assertEqual(
            replies.home_line({"unit_price_home": 0.001, "best": None}, "g"),
            "In SGD: $0.10/100 g. No SGD price to compare with yet.",
        )

    def test_the_rate_line_says_where_the_rate_came_from(self):
        event = ev(
            total_price=18, currency="MYR", fx_to_home=0.31502, fx_date="2026-11-13"
        )
        self.assertEqual(
            replies.rate_line({**event, "fx_source": "frankfurter"}),
            "Rate RM1 = $0.315 (13 Nov).",
        )
        self.assertEqual(
            replies.rate_line(
                {**event, "fx_source": "written", "fx_to_home": 0.316667}
            ),
            "Rate RM1 = $0.317, from your two prices.",
        )
        self.assertEqual(
            replies.rate_line(ev(total_price=18, currency="MYR")),
            "No MYR rate to hand, so this is compared in MYR only.",
        )
        self.assertEqual(replies.rate_line(ev(total_price=18, currency="SGD")), "")

    def test_a_foreign_entry_shows_its_price_and_the_sgd_one(self):
        event = ev(
            qty=5000,
            total_price=18,
            unit_price=0.0036,
            currency="MYR",
            store="Lotus's",
            total_price_home=5.67,
            fx_to_home=0.31502,
            fx_date="2026-11-13",
            fx_source="frankfurter",
        )
        self.assertEqual(
            replies.summary(RICE, event),
            "bought 5 kg for RM18.00 (≈ $5.67) at Lotus's (RM0.36/100 g)",
        )
        written = {**event, "total_price_home": 5.7, "fx_source": "written"}
        self.assertEqual(
            replies.summary(RICE, written),
            "bought 5 kg for RM18.00 ($5.70) at Lotus's (RM0.36/100 g)",
        )

    def test_a_question_keeps_the_currency_when_it_asks_for_the_amount_again(self):
        entry = {
            "action": "bought",
            "phrase": "toilet paper",
            "quantity": {"kind": "packs", "packs": 2},
            "total_price": 18,
            "currency": "MYR",
            "total_price_home": 5.7,
            "store": "Lotus",
        }
        question = replies.ask_pack_size(
            {"name": "Toilet paper", "base_unit": "roll"}, entry
        )
        self.assertIn("+ toilet paper 2x10rolls RM18.00 ($5.70) @Lotus", question)
        self.assertEqual(
            structured.parse_line("+ toilet paper 2x10rolls RM18.00 ($5.70) @Lotus")[
                "total_price_home"
            ],
            5.7,
        )

    def test_the_help_shows_the_currencies_and_its_example_parses(self):
        for text in ("RM12.90", "US$12.90", "¥12.90", "12.90 yuan"):
            self.assertIn(text, replies.HELP)
        example = replies.HELP.split("Add what it cost in SGD if you know it: ")[
            1
        ].split(". Otherwise")[0]
        self.assertEqual(structured.parse_line(example)["total_price_home"], 5.7)

    def test_an_untracked_currency(self):
        self.assertEqual(
            replies.untracked_currency("JPY"),
            "I don't track JPY prices yet, so that line isn't recorded. Prices can be in SGD ($12.90), "
            "MYR (RM12.90), USD (US$12.90) or CNY (¥12.90).",
        )


if __name__ == "__main__":
    unittest.main()
