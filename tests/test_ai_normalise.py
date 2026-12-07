"""Free-text fallback tests: cleaning the model's output and building the prompt. No network."""

import json
import unittest
from datetime import date
from unittest import mock

import fakes  # noqa: F401  (puts src/ on sys.path)

from ai import calls, grounding, prompts

KNOWN = {"toilet-paper", "dish-soap"}


def raw_event(**fields):
    event = {
        "action": "bought",
        "item_id": "toilet-paper",
        "item_name": "TP",
        "base_unit": "roll",
        "quantity_text": "2 packs of 10 rolls",
        "total_price": 12.9,
        "currency": "SGD",
        "total_price_home": None,
        "store": "FairPrice",
        "brand": None,
    }
    event.update(fields)
    return event


def normalise_one(**fields):
    events, _ = calls.normalise_free_text(
        {"events": [raw_event(**fields)], "clarify": None}, KNOWN
    )
    return events[0] if events else None


class NormaliseTest(unittest.TestCase):
    def test_clean_event_passes_through_with_price_renamed(self):
        self.assertEqual(
            normalise_one(),
            calls.FreeTextEvent(
                **{
                    "action": "bought",
                    "item_id": "toilet-paper",
                    "item_name": "TP",
                    "base_unit": "roll",
                    "quantity_text": "2 packs of 10 rolls",
                    "total_price": 12.9,
                    "currency": "SGD",
                    "total_price_home": None,
                    "store": "FairPrice",
                    "brand": None,
                    "adds": False,
                    "expiry_text": None,
                    "description": None,
                }
            ),
        )

    def test_only_a_count_adds_to_an_earlier_count(self):
        self.assertTrue(normalise_one(action="stock_count", adds_to_count=True).adds)
        self.assertFalse(normalise_one(action="bought", adds_to_count=True).adds)
        self.assertFalse(normalise_one(action="stock_count", adds_to_count="yes").adds)

    def test_enum_values_are_matched_case_insensitively(self):
        event = normalise_one(action="Bought", base_unit="ROLL")
        self.assertEqual((event.action, event.base_unit), ("bought", "roll"))

    def test_unknown_action_or_missing_name_drops_the_event(self):
        self.assertIsNone(normalise_one(action="borrowed"))
        self.assertIsNone(normalise_one(item_name="  "))
        self.assertIsNone(normalise_one(item_name=None))

    def test_unknown_base_unit_falls_back_to_piece(self):
        self.assertEqual(normalise_one(base_unit="bottle").base_unit, "piece")

    def test_item_id_that_is_not_known_becomes_a_new_item(self):
        self.assertIsNone(normalise_one(item_id="toilet-roll").item_id)
        self.assertIsNone(normalise_one(item_id=None).item_id)
        self.assertEqual(normalise_one(item_id="Toilet-Paper ").item_id, "toilet-paper")

    def test_non_positive_and_non_numeric_prices_become_unknown(self):
        for bad in (0, -1, "2", True, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                self.assertIsNone(normalise_one(total_price=bad).total_price)

    def test_quantity_text_is_kept_as_written_for_the_code_to_read(self):
        self.assertEqual(
            normalise_one(quantity_text=" 2 sticks ").quantity_text, "2 sticks"
        )
        for blank in ("", "  ", None, 2):
            with self.subTest(blank=blank):
                self.assertIsNone(normalise_one(quantity_text=blank).quantity_text)

    def test_blank_store_and_brand_become_none(self):
        event = normalise_one(store="  ", brand="")
        self.assertEqual((event.store, event.brand), (None, None))

    def test_clarify_is_trimmed_and_blank_means_none(self):
        self.assertEqual(
            calls.normalise_free_text({"events": [], "clarify": " Which one? "}, KNOWN),
            ([], "Which one?"),
        )
        self.assertEqual(
            calls.normalise_free_text({"events": [], "clarify": ""}, KNOWN), ([], None)
        )

    def test_garbage_output_gives_nothing(self):
        for garbage in (
            None,
            [],
            "text",
            {"events": "none"},
            {"events": [None, 3, "x"]},
        ):
            with self.subTest(garbage=garbage):
                self.assertEqual(calls.normalise_free_text(garbage, KNOWN), ([], None))


class PromptTest(unittest.TestCase):
    ITEMS = [
        {
            "item_id": "toilet-paper",
            "name": "Toilet paper",
            "base_unit": "roll",
            "aliases": ["loo roll", "TP"],
        },
        {
            "item_id": "dish-soap",
            "name": "Dishwashing liquid",
            "base_unit": "ml",
            "aliases": [],
        },
    ]

    def test_user_content_follows_the_plan_layout(self):
        content = calls.free_text_content(
            "finished the dish soap", "Mei", self.ITEMS, date(2026, 10, 9)
        )
        self.assertEqual(
            content,
            "\n".join(
                [
                    "Sender: Mei",
                    "Today: 2026-10-09 (Fri)",
                    "Known items (id | name | base unit | aliases):",
                    "toilet-paper | Toilet paper | roll | loo roll, TP",
                    "dish-soap | Dishwashing liquid | ml |",
                    "",
                    "Message:",
                    "finished the dish soap",
                ]
            ),
        )

    def test_user_content_lists_the_known_brands(self):
        items = self.ITEMS + [
            {
                "item_id": "shampoo",
                "name": "Shampoo",
                "base_unit": "ml",
                "aliases": [],
                "brands": ["na"],
            }
        ]
        content = calls.free_text_content(
            "I have 2 bottles of na hair conditioner",
            "Mei",
            items,
            date(2026, 11, 3),
            ["Lux"],
        )
        self.assertIn(
            "shampoo | Shampoo | ml |\nKnown brands: Lux, na\n\nMessage:", content
        )

    def test_user_content_with_no_items(self):
        content = calls.free_text_content("hi", "Mei", [], date(2026, 10, 9))
        self.assertIn("(none yet)", content)

    def test_schema_requires_every_field_and_forbids_extras(self):
        event_schema = prompts.FREE_TEXT_SCHEMA["properties"]["events"]["items"]
        for schema in (prompts.FREE_TEXT_SCHEMA, event_schema):
            self.assertEqual(sorted(schema["required"]), sorted(schema["properties"]))
            self.assertIs(schema["additionalProperties"], False)

    def test_every_example_in_the_system_prompt_is_valid_for_its_own_known_items(self):
        examples = prompts.FREE_TEXT_PROMPT.split("## Examples")[1].split("\n\n")[2:]
        self.assertGreaterEqual(len(examples), 10)
        fields = set(
            prompts.FREE_TEXT_SCHEMA["properties"]["events"]["items"]["required"]
        )
        for example in examples:
            lines = example.strip().splitlines()
            # A message can run over several lines, from "Message: " to the line before "Output: ".
            start = next(
                index
                for index, line in enumerate(lines)
                if line.startswith("Message: ")
            )
            message = "\n".join(lines[start:-1]).removeprefix("Message: ")
            with self.subTest(example=message[:60]):
                self.assertTrue(lines[0].startswith("Known items"))
                known = {
                    line.split(" | ")[0] for line in lines[1:start] if " | " in line
                }
                data = json.loads(lines[-1].removeprefix("Output: "))
                self.assertEqual(set(data), {"events", "clarify"})
                for event in data["events"]:
                    self.assertEqual(set(event), fields)
                    self.assertIn(event["item_id"], known | {None})
                kept, _ = calls.normalise_free_text(data, known)
                self.assertEqual(len(kept), len(data["events"]))
                # The examples have to practise what the prompt asks: everything copied from the message.
                grounded = grounding.ground_free_text(kept, message)
                self.assertEqual(len(grounded), len(kept))
                for entry, event in zip(grounded, kept):
                    self.assertEqual(entry.missed, ())
                    self.assertEqual(
                        entry.quantity is None, event.quantity_text is None
                    )


class ParseTest(unittest.TestCase):
    def test_parse_free_text_sends_the_prompt_and_returns_normalised_events(self):
        output = {"events": [raw_event(action="Bought")], "clarify": None}
        message = {
            "model": "claude-haiku-5-5",
            "usage": {"input_tokens": 1500, "output_tokens": 80},
        }
        with mock.patch.object(
            calls.claude_api, "complete_json", return_value=(output, message)
        ) as call:
            parsed = calls.parse_free_text(
                "bought TP", "Mei", PromptTest.ITEMS, date(2026, 10, 9)
            )
        system, user, schema = call.call_args.args
        self.assertIs(system, prompts.FREE_TEXT_PROMPT)
        self.assertIs(schema, prompts.FREE_TEXT_SCHEMA)
        self.assertTrue(user.endswith("Message:\nbought TP"))
        self.assertEqual([event.action for event in parsed.events], ["bought"])
        self.assertIsNone(parsed.clarify)
        self.assertEqual(parsed.usage["input_tokens"], 1500)
        self.assertEqual(parsed.model, "claude-haiku-5-5")


if __name__ == "__main__":
    unittest.main()
