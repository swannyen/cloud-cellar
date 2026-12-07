"""Tests for the shared helpers: settings, times and numbers."""

import os
import unittest
from datetime import date
from unittest import mock

import fakes  # noqa: F401  (puts src/ on sys.path)

from common import numeric, settings, timeutil
from common.settings import Settings


class SettingsTest(unittest.TestCase):
    def test_every_setting_is_read_from_the_environment(self):
        found = Settings.from_env(
            {
                "TABLE_NAME": "stock",
                "PARAM_PREFIX": "/bettynuffbot/",
                "ALLOWED_CHAT_IDS": "-4123456789, 987654321,",
                "CLAUDE_MODEL": "claude-sonnet-5-5",
                "HOME_CURRENCY": "MYR",
                "FREE_TEXT_AI": " OFF ",
            }
        )
        self.assertEqual(
            found,
            Settings(
                table_name="stock",
                param_prefix="/bettynuffbot",
                allowed_chat_ids=frozenset({-4123456789, 987654321}),
                claude_model="claude-sonnet-5-5",
                home_currency="MYR",
                free_text_ai=False,
            ),
        )

    def test_defaults_match_the_template(self):
        found = Settings.from_env({})
        self.assertEqual(
            (found.claude_model, found.home_currency, found.free_text_ai),
            ("claude-haiku-5-5", "SGD", True),
        )
        self.assertEqual(found.allowed_chat_ids, frozenset())

    def test_get_sees_a_changed_variable(self):
        with mock.patch.dict(os.environ, {"HOME_CURRENCY": "MYR"}):
            self.assertEqual(settings.get().home_currency, "MYR")
        with mock.patch.dict(os.environ, {"HOME_CURRENCY": "SGD"}):
            self.assertEqual(settings.get().home_currency, "SGD")

    def test_secrets_can_be_given_for_a_local_run(self):
        with mock.patch.object(settings, "_secrets", None):
            settings.use_secrets({"anthropic-key": "test-key"})
            self.assertEqual(settings.secret("anthropic-key"), "test-key")


class TimeTest(unittest.TestCase):
    def test_iso_times_round_trip(self):
        at = "2026-10-09T10:00:00Z"
        self.assertEqual(timeutil.iso_utc(timeutil.epoch(at)), at)
        self.assertEqual(
            timeutil.epoch("2026-10-09T10:00:00+00:00"), timeutil.epoch(at)
        )

    def test_days_and_months_are_singapore_time(self):
        late_evening_utc = "2026-10-09T16:30:00Z"
        self.assertEqual(timeutil.sgt_date(late_evening_utc), date(2026, 10, 10))
        self.assertEqual(
            timeutil.sgt_date_at(timeutil.epoch(late_evening_utc)), date(2026, 10, 10)
        )
        self.assertEqual(
            timeutil.month_key(timeutil.epoch("2026-10-31T16:30:00Z")), "2026-11"
        )

    def test_a_day_on_its_own_is_noon_in_singapore(self):
        self.assertEqual(timeutil.sgt_noon(date(2026, 9, 15)), "2026-09-15T04:00:00Z")


class NumberTest(unittest.TestCase):
    def test_rounded_gives_whole_numbers_as_ints(self):
        self.assertEqual(numeric.rounded(2.0), 2)
        self.assertIsInstance(numeric.rounded("2"), int)
        self.assertEqual(numeric.rounded(0.1 + 0.2), 0.3)

    def test_only_finite_numbers_above_zero_are_positive(self):
        for value in (1, 0.5):
            self.assertTrue(numeric.is_positive(value))
        for value in (0, -1, float("inf"), float("nan"), True, "5", None):
            self.assertFalse(numeric.is_positive(value), value)


if __name__ == "__main__":
    unittest.main()
