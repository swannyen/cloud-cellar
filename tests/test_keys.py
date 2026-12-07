"""Key format tests: every table key, and the button data, is written and read in one place."""

import unittest

import fakes  # noqa: F401  (puts src/ on sys.path)

from bot import buttons
from ledger.outcomes import Applied, Recorded
from storage import keys

AT = "2026-10-09T10:00:00Z"


class EventKeyTest(unittest.TestCase):
    def test_an_event_key_is_written_and_read_back(self):
        sk = keys.event_sk(AT, 5, 2)
        self.assertEqual(sk, f"{AT}#5#2")
        self.assertEqual(keys.parse_event_sk(sk), keys.EventKey(AT, "5", "2"))
        self.assertEqual(keys.message_of(sk), f"{AT}#5")
        self.assertIsNone(keys.parse_event_sk("not-an-event-key"))

    def test_lines_sort_as_numbers(self):
        sks = [keys.event_sk(AT, 5, line) for line in (10, 2, 1)]
        self.assertEqual(
            sorted(sks, key=keys.event_order),
            [f"{AT}#5#1", f"{AT}#5#2", f"{AT}#5#10"],
        )

    def test_an_event_partition_names_its_item(self):
        self.assertEqual(keys.event_pk("rice"), "EVT#rice")
        self.assertEqual(keys.item_id_of("EVT#rice"), "rice")
        self.assertTrue(keys.is_event_pk("EVT#rice"))
        with self.assertRaises(ValueError):
            keys.item_id_of("ITEM")

    def test_undo_goes_by_when_an_entry_was_logged(self):
        self.assertEqual(
            keys.recent_sk("2026-11-03T04:00:00Z", f"{AT}#5#2"),
            "2026-11-03T04:00:00Z#5#2",
        )

    def test_the_other_keys(self):
        self.assertEqual(keys.user_pk(42), "USER#42")
        self.assertEqual(keys.pending_pk(7, 0), "PEND#7#0")
        self.assertEqual(keys.update_pk(7), "UPD#7")
        self.assertEqual(keys.kind_of("EVT#rice"), "EVT")
        self.assertEqual(keys.kind_of("ITEM"), "ITEM")


class ButtonDataTest(unittest.TestCase):
    def test_the_rows_for_a_guess_are_read_back_as_taps(self):
        applied = Applied(
            outcomes=[Recorded(index=1, item={}, event=None, guessed="hand masks")]
        )
        ((same, new),) = buttons.confirm_rows(applied, 5)
        self.assertEqual(same, ("Same item", "m:same:5:1"))
        self.assertEqual(new, ("New item: Hand masks", "m:new:5:1"))
        self.assertEqual(buttons.read_tap(same[1]), buttons.MatchTap("same", "5", "1"))
        self.assertEqual(buttons.read_tap(new[1]).suffix, ":5:1")

    def test_other_data_is_not_a_tap(self):
        for data in (None, "", "m:maybe:5:1", "x:same:5:1", "m:same:5"):
            self.assertIsNone(buttons.read_tap(data), data)

    def test_only_guesses_get_buttons(self):
        applied = Applied(
            outcomes=[Recorded(index=0, item={}, event=None, guessed=None)]
        )
        self.assertEqual(buttons.confirm_rows(applied, 5), [])


if __name__ == "__main__":
    unittest.main()
