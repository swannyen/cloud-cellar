"""Store tests: key layout and number conversion, against an in-memory table."""

import time
import unittest
from decimal import Decimal
from unittest import mock

from fakes import FakeTable, put_event

from common.datatypes import PendingMatch
from storage import store


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.table = FakeTable()
        patch = mock.patch.object(store, "_table", self.table)
        patch.start()
        self.addCleanup(patch.stop)

    def test_first_delivery_is_true_once_per_update(self):
        self.assertTrue(store.first_delivery(7))
        self.assertFalse(store.first_delivery(7))
        self.assertTrue(store.first_delivery(8))

    def test_other_dynamodb_errors_are_raised(self):
        self.table.fail_with = "ProvisionedThroughputExceededException"
        with self.assertRaises(Exception):
            store.first_delivery(7)

    def test_numbers_are_stored_as_decimals_and_read_back_as_python_numbers(self):
        put_event(
            "rice",
            "2026-10-09T10:00:00Z#1#0",
            {"action": "bought", "packs": 2, "unit_price": 0.645},
        )
        raw = self.table.rows[("EVT#rice", "2026-10-09T10:00:00Z#1#0")]
        self.assertEqual(raw["unit_price"], Decimal("0.645"))
        event = store.list_events("rice")[0]
        self.assertEqual((event.packs, event.unit_price), (2, 0.645))
        self.assertIsInstance(event.packs, int)
        self.assertIsInstance(event.unit_price, float)

    def test_unknown_values_are_not_stored(self):
        put_event("rice", "sk", {"action": "finished", "packs": None, "store": None})
        self.assertEqual(
            set(self.table.rows[("EVT#rice", "sk")]), {"pk", "sk", "action", "at"}
        )

    def test_items_use_the_item_partition_and_round_trip(self):
        item = {
            "item_id": "rice",
            "name": "Rice",
            "base_unit": "g",
            "aliases": ["beras"],
            "stock_est": 1.5,
        }
        self.assertTrue(store.create_item(item))
        self.assertFalse(store.create_item(dict(item, name="Other")))
        self.assertIn(("ITEM", "rice"), self.table.rows)
        self.assertNotIn("item_id", self.table.rows[("ITEM", "rice")])
        self.assertEqual(store.get_item("rice"), item)
        self.assertEqual(store.list_items(), [item])
        self.assertIsNone(store.get_item("nope"))

    def add_rice(self, aliases=()):
        store.create_item(
            {
                "item_id": "rice",
                "name": "Rice",
                "base_unit": "g",
                "aliases": list(aliases),
            }
        )

    def test_set_item_fields_changes_only_those_and_delete_removes(self):
        self.add_rice(["beras"])
        self.assertTrue(
            store.set_item_fields("rice", {"status": "out", "stock_est": 0})
        )
        self.assertEqual(
            store.get_item("rice"),
            {
                "item_id": "rice",
                "name": "Rice",
                "base_unit": "g",
                "aliases": ["beras"],
                "status": "out",
                "stock_est": 0,
            },
        )
        # None removes an attribute.
        store.set_item_fields("rice", {"stock_est": None})
        self.assertNotIn("stock_est", store.get_item("rice"))
        store.delete_item("rice")
        self.assertEqual(store.list_items(), [])

    def test_set_item_fields_never_brings_back_a_removed_item(self):
        self.assertFalse(store.set_item_fields("rice", {"status": "ok"}))
        self.assertEqual(self.table.keys("ITEM"), [])

    def test_aliases_are_appended_and_removed_one_at_a_time(self):
        self.add_rice()
        self.assertTrue(store.add_alias("rice", "beras", 30))
        self.assertTrue(store.add_alias("rice", "mi", 30))
        self.assertFalse(store.add_alias("rice", "beras", 30))  # already there
        self.assertEqual(store.get_item("rice")["aliases"], ["beras", "mi"])
        self.assertTrue(store.remove_alias("rice", "beras"))
        self.assertFalse(store.remove_alias("rice", "beras"))
        self.assertEqual(store.get_item("rice")["aliases"], ["mi"])

    def test_a_full_alias_list_takes_no_more(self):
        self.add_rice(["a", "b"])
        self.assertFalse(store.add_alias("rice", "c", 2))
        self.assertEqual(store.get_item("rice")["aliases"], ["a", "b"])

    def test_an_item_stored_without_aliases_can_get_one(self):
        self.table.rows[("ITEM", "rice")] = {"pk": "ITEM", "sk": "rice", "name": "Rice"}
        self.assertTrue(store.add_alias("rice", "beras", 30))
        self.assertEqual(store.get_item("rice")["aliases"], ["beras"])

    def test_no_alias_for_an_item_that_is_gone(self):
        self.assertFalse(store.add_alias("rice", "beras", 30))
        self.assertEqual(self.table.keys("ITEM"), [])

    def test_removing_an_alias_after_the_list_changed_removes_the_right_one(self):
        self.add_rice(["a", "b", "c"])
        moved = []

        def someone_else_removes_a(key):
            # The first removal is aimed at index 1 ("b"); "a" goes first, so "b" moves to 0.
            if not moved:
                moved.append(key)
                row = self.table.rows[("ITEM", "rice")]
                row["aliases"] = row["aliases"][1:]

        self.table.before_update = someone_else_removes_a
        self.assertTrue(store.remove_alias("rice", "b"))
        self.assertEqual(store.get_item("rice")["aliases"], ["c"])

    def test_events_come_back_oldest_first_across_pages(self):
        for day in (3, 1, 2):
            put_event("rice", f"2026-10-0{day}T00:00:00Z#{day}#0", {"action": "bought"})
        put_event("eggs", "2026-10-01T00:00:00Z#9#0", {"action": "bought"})
        self.table.page_size = 2
        self.assertEqual(
            [event.sk[:10] for event in store.list_events("rice")],
            ["2026-10-01", "2026-10-02", "2026-10-03"],
        )

    def test_the_lines_of_one_message_come_back_in_the_order_they_were_written(self):
        for line in (0, 2, 10, 1):
            put_event(
                "rice", f"2026-11-03T04:24:25Z#5#{line}", {"action": "stock_count"}
            )
        put_event("rice", "2026-11-03T04:24:24Z#4#11", {"action": "bought"})
        self.assertEqual(
            [event.sk[-5:] for event in store.list_events("rice")],
            ["#4#11", "Z#5#0", "Z#5#1", "Z#5#2", "#5#10"],
        )

    def test_recent_events_are_kept_per_user_oldest_first_with_a_day_to_live(self):
        before = int(time.time())
        self.assertEqual(store.list_recent_events(42), [])
        store.add_recent_event(
            42,
            "2026-10-09T10:00:00Z#2#0",
            {"event_pk": "EVT#rice", "summary": "bought 5 kg"},
        )
        store.add_recent_event(42, "2026-10-09T09:00:00Z#1#0", {"event_pk": "EVT#eggs"})
        store.add_recent_event(43, "2026-10-09T09:30:00Z#3#0", {"event_pk": "EVT#milk"})
        recent = store.list_recent_events(42)
        self.assertEqual(
            [record["event_pk"] for record in recent], ["EVT#eggs", "EVT#rice"]
        )
        self.assertGreaterEqual(recent[0]["ttl"], before + 24 * 60 * 60)
        store.delete_recent_event(42, "2026-10-09T10:00:00Z#2#0")
        self.assertEqual(
            self.table.keys("USER#42"), [("USER#42", "2026-10-09T09:00:00Z#1#0")]
        )

    def test_stores(self):
        self.assertEqual(store.list_stores(), [])
        store.save_store("don-don-donki", "Don Don Donki", "2026-10-09T10:00:00Z")
        self.assertEqual(
            store.list_stores(),
            [
                {
                    "pk": "STORE",
                    "sk": "don-don-donki",
                    "store_id": "don-don-donki",
                    "name": "Don Don Donki",
                    "aliases": [],
                    "last_used_at": "2026-10-09T10:00:00Z",
                }
            ],
        )
        store.delete_store("don-don-donki")
        self.assertEqual(store.list_stores(), [])

    def test_taught_unit_words(self):
        self.assertEqual(store.list_units(), {})
        store.save_unit("sticks", "pcs", "Mei")
        store.save_unit("ctn", "carton", "Jun")
        self.assertEqual(store.list_units(), {"sticks": "pcs", "ctn": "carton"})
        self.assertEqual(self.table.rows[("UNIT", "sticks")]["added_by"], "Mei")
        store.delete_unit("sticks")
        self.assertEqual(store.list_units(), {"ctn": "carton"})

    def test_taught_brands(self):
        self.assertEqual(store.list_brands(), [])
        store.save_brand("kans", "KANS", "Mei")
        store.save_brand("royal umbrella", "Royal Umbrella", "Jun")
        self.assertEqual(store.list_brands(), ["KANS", "Royal Umbrella"])
        self.assertEqual(self.table.rows[("BRAND", "kans")]["added_by"], "Mei")
        store.delete_brand("kans")
        self.assertEqual(store.list_brands(), ["Royal Umbrella"])

    def test_pending_confirmations_live_for_a_week(self):
        before = int(time.time())
        self.assertIsNone(store.get_pending(7, 0))
        pending = PendingMatch(
            phrase="loo roll",
            matched_item_id="toilet-paper",
            event_pk="EVT#toilet-paper",
            event_sk="2026-10-09T10:00:00Z#7#0",
            base_unit="roll",
        )
        store.put_pending(7, 0, pending)
        self.assertEqual(self.table.keys("PEND#"), [("PEND#7#0", "-")])
        self.assertGreaterEqual(
            self.table.rows[("PEND#7#0", "-")]["ttl"], before + 7 * 24 * 60 * 60
        )
        # Button data arrives as text, so the same record has to be found by "7" and "0".
        self.assertEqual(store.get_pending("7", "0"), pending)
        store.delete_pending("7", "0")
        self.assertIsNone(store.get_pending(7, 0))

    def test_a_pending_match_can_be_taken_only_once(self):
        pending = PendingMatch(
            "loo roll", "toilet-paper", "EVT#toilet-paper", "x#7#0", "roll"
        )
        store.put_pending(7, 0, pending)
        self.assertEqual(store.take_pending("7", "0"), pending)
        self.assertIsNone(store.take_pending("7", "0"))
        self.assertEqual(self.table.keys("PEND#"), [])

    def test_stats_counters_add_up_per_month(self):
        store.add_stats("2026-10", {"lines_structured": 2, "ai_match_calls": 1})
        store.add_stats(
            "2026-10", {"lines_structured": 3, "lines_rejected": 1, "ai_match_calls": 0}
        )
        store.add_stats("2026-11", {"lines_structured": 7})
        self.assertEqual(
            self.table.keys("STATS"), [("STATS", "2026-10"), ("STATS", "2026-11")]
        )
        self.assertEqual(
            store.get_stats("2026-10"),
            {
                "lines_structured": 5,
                "ai_match_calls": 1,
                "ai_full_calls": 0,
                "lines_rejected": 1,
            },
        )

    def test_stats_with_nothing_to_add_write_nothing(self):
        store.add_stats("2026-10", {})
        store.add_stats("2026-10", {"lines_structured": 0})
        self.assertEqual(self.table.keys(), [])
        self.assertEqual(set(store.get_stats("2026-10").values()), {0})


if __name__ == "__main__":
    unittest.main()
