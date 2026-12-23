# tests/test_deepseek_pricing_unit.py
"""
TR-11a: DeepSeek's prices depend on the time of day, and its API returns no cost.

DeepSeek's pricing page (https://api-docs.deepseek.com/quick_start/pricing, read 2026-11-26) gives, per 1M tokens, an
off-peak and a peak price (peak is exactly double) for cache hits, cache misses and output. Peak is 01:00-04:00 and
06:00-10:00 UTC, Monday to Friday; Chinese public holidays are off-peak all day. LiteLLM's table holds one key per schedule,
so the cost counter priced DeepSeek at one flat rate (and, until 2026-11-26, not at all: see test_usage_accounting_unit).

  * is_peak          the schedule: the window edges, weekends, another timezone, a holiday list
  * price_call       the arithmetic: hits, misses, output, the peak multiplier, a model that is not in the table
  * the resolver     DeepSeek models are priced from this table, everything else from LiteLLM

Run with:
    pytest tests/test_deepseek_pricing_unit.py -v
"""

from __future__ import annotations

import datetime as dt
import unittest
from unittest.mock import patch

from config import settings
from providers.capability.deepseek import pricing

UTC = dt.timezone.utc


def at(day, hour, minute=0):
    """A UTC time in the week of Monday 2026-11-23 (23 Mon, 24 Tue, 25 Wed, 26 Thu, 27 Fri, 28 Sat, 29 Sun)."""
    return dt.datetime(2026, 11, day, hour, minute, tzinfo=UTC)


class TestSchedule(unittest.TestCase):
    def test_the_two_peak_windows_include_their_start_and_exclude_their_end(self):
        for when, peak in ((at(26, 0, 59), False), (at(26, 1, 0), True), (at(26, 3, 59), True), (at(26, 4, 0), False),
                           (at(26, 5, 59), False), (at(26, 6, 0), True), (at(26, 9, 59), True), (at(26, 10, 0), False),
                           (at(26, 14, 30), False), (at(26, 23, 59), False), (at(26, 0, 0), False)):
            with self.subTest(when=when.isoformat()):
                self.assertEqual(pricing.is_peak(when), peak)

    def test_every_weekday_has_peak_hours(self):
        for day in (23, 24, 25, 26, 27):
            with self.subTest(day=day):
                self.assertTrue(pricing.is_peak(at(day, 2)))
                self.assertTrue(pricing.is_peak(at(day, 7)))

    def test_the_weekend_is_off_peak_all_day(self):
        for day in (28, 29):
            for hour in (2, 7, 9):
                with self.subTest(day=day, hour=hour):
                    self.assertFalse(pricing.is_peak(at(day, hour)))

    def test_the_week_is_judged_in_utc_not_in_the_callers_timezone(self):
        ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
        self.assertTrue(pricing.is_peak(dt.datetime(2026, 11, 26, 7, 30, tzinfo=ist)), "07:30 IST is 02:00 UTC on Thursday: peak")
        self.assertFalse(pricing.is_peak(dt.datetime(2026, 11, 26, 20, 0, tzinfo=ist)), "20:00 IST is 14:30 UTC: off-peak")
        # Friday 23:00 in New York is Saturday 04:00 UTC: weekend
        ny = dt.timezone(dt.timedelta(hours=-5))
        self.assertFalse(pricing.is_peak(dt.datetime(2026, 11, 27, 23, 0, tzinfo=ny)))
        # Sunday 21:00 in New York is Monday 02:00 UTC: peak
        self.assertTrue(pricing.is_peak(dt.datetime(2026, 11, 29, 21, 0, tzinfo=ny)))

    def test_a_time_without_a_timezone_is_taken_as_utc(self):
        self.assertTrue(pricing.is_peak(dt.datetime(2026, 11, 26, 2, 0)))
        self.assertFalse(pricing.is_peak(dt.datetime(2026, 11, 26, 14, 0)))

    def test_no_time_means_now(self):
        fixed = at(26, 2)
        with patch.object(pricing.datetime, "datetime", wraps=dt.datetime) as fake:
            fake.now.return_value = fixed
            self.assertTrue(pricing.is_peak())
            fake.now.return_value = at(26, 14)
            self.assertFalse(pricing.is_peak())

    def test_a_configured_holiday_is_off_peak_all_day(self):
        with patch.object(settings, "DEEPSEEK_OFFPEAK_DATES", "2026-11-25, 2026-11-26"):
            self.assertFalse(pricing.is_peak(at(26, 2)))
            self.assertFalse(pricing.is_peak(at(25, 7)))
            self.assertTrue(pricing.is_peak(at(24, 2)), "a day not on the list is unchanged")
            self.assertTrue(pricing.is_peak(at(27, 2)))

    def test_with_no_holiday_list_a_weekday_is_always_judged_by_the_hours(self):
        with patch.object(settings, "DEEPSEEK_OFFPEAK_DATES", ""):
            self.assertTrue(pricing.is_peak(at(26, 2)))

    def test_the_hours_can_be_changed_and_garbage_in_them_is_skipped(self):
        with patch.object(settings, "DEEPSEEK_PEAK_HOURS_UTC", "12-14"):
            self.assertTrue(pricing.is_peak(at(26, 13)))
            self.assertFalse(pricing.is_peak(at(26, 2)))
        with patch.object(settings, "DEEPSEEK_PEAK_HOURS_UTC", "1.5-4"):          # minutes count when a window starts mid-hour
            self.assertFalse(pricing.is_peak(at(26, 1, 29)))
            self.assertTrue(pricing.is_peak(at(26, 1, 30)))
        with patch.object(settings, "DEEPSEEK_PEAK_HOURS_UTC", "oops,1-4,9"):
            self.assertTrue(pricing.is_peak(at(26, 2)))
            self.assertFalse(pricing.is_peak(at(26, 7)))


class TestPrice(unittest.TestCase):
    OFF = at(26, 14, 30)
    PEAK = at(26, 7, 30)

    def test_flash_off_peak_follows_the_published_rates(self):
        # 1M uncached input at 0.15 + 100k output at 0.60 per million
        self.assertAlmostEqual(pricing.price_call("deepseek-flash", 1_000_000, 100_000, 0, self.OFF), 0.15 + 0.06, places=9)

    def test_peak_is_double(self):
        off = pricing.price_call("deepseek-flash", 1_000_000, 100_000, 0, self.OFF)
        peak = pricing.price_call("deepseek-flash", 1_000_000, 100_000, 0, self.PEAK)
        self.assertAlmostEqual(peak, 2 * off, places=9)
        self.assertAlmostEqual(peak, 0.30 + 0.12, places=9)

    def test_cache_hits_are_billed_at_the_cache_rate_and_the_rest_as_misses(self):
        # 800k hits at 0.003 + 200k misses at 0.15 + 100k output at 0.60 per million
        got = pricing.price_call("deepseek-flash", 1_000_000, 100_000, 800_000, self.OFF)
        self.assertAlmostEqual(got, 0.0024 + 0.03 + 0.06, places=9)
        self.assertAlmostEqual(pricing.price_call("deepseek-flash", 1_000_000, 100_000, 800_000, self.PEAK), 2 * got, places=9)

    def test_more_cached_than_prompt_is_cut_to_the_prompt(self):
        self.assertAlmostEqual(pricing.price_call("deepseek-flash", 100, 0, 5000, self.OFF),
                               pricing.price_call("deepseek-flash", 100, 0, 100, self.OFF), places=12)

    def test_negative_or_missing_counts_are_zero(self):
        self.assertEqual(pricing.price_call("deepseek-flash", -5, None, -1, self.OFF), 0.0)

    def test_pro_has_its_own_rates(self):
        self.assertAlmostEqual(pricing.price_call("deepseek-v4-pro", 1_000_000, 100_000, 0, self.OFF), 0.66 + 0.198, places=9)
        self.assertAlmostEqual(pricing.price_call("deepseek-v4-pro", 1_000_000, 0, 1_000_000, self.OFF), 0.022, places=9)

    def test_the_other_flash_names_cost_the_same(self):
        flash = pricing.price_call("deepseek-flash", 1000, 100, 0, self.OFF)
        for name in ("deepseek-v4-flash", "deepseek-v4-flash-vision-exp", "deepseek/deepseek-flash", "DeepSeek-Flash"):
            with self.subTest(name=name):
                self.assertEqual(pricing.price_call(name, 1000, 100, 0, self.OFF), flash)

    def test_a_model_that_is_not_in_the_table_is_none_so_litellm_can_price_it(self):
        self.assertIsNone(pricing.price_call("deepseek-chat", 1000, 100, 0, self.OFF))
        self.assertIsNone(pricing.price_call("", 1000, 100, 0, self.OFF))
        self.assertIsNone(pricing.price_call(None, 1000, 100, 0, self.OFF))

    def test_a_broken_table_entry_is_none_not_a_crash(self):
        with patch.dict(settings.DEEPSEEK_PRICES_PER_M, {"deepseek-broken": {"cache_hit": 1}, "deepseek-str": "x"}):
            self.assertIsNone(pricing.price_call("deepseek-broken", 10, 10, 0, self.OFF))
            self.assertIsNone(pricing.price_call("deepseek-str", 10, 10, 0, self.OFF))

    def test_the_table_and_the_multiplier_can_be_changed(self):
        with patch.dict(settings.DEEPSEEK_PRICES_PER_M, {"deepseek-flash": {"cache_hit": 1.0, "cache_miss": 2.0, "output": 3.0}}):
            self.assertAlmostEqual(pricing.price_call("deepseek-flash", 1_000_000, 1_000_000, 0, self.OFF), 5.0, places=9)
            with patch.object(settings, "DEEPSEEK_PEAK_MULTIPLIER", 3.0):
                self.assertAlmostEqual(pricing.price_call("deepseek-flash", 1_000_000, 1_000_000, 0, self.PEAK), 15.0, places=9)

    def test_the_built_in_table_matches_the_published_page(self):
        flash, pro = settings.DEEPSEEK_PRICES_PER_M["deepseek-flash"], settings.DEEPSEEK_PRICES_PER_M["deepseek-v4-pro"]
        self.assertEqual((flash["cache_hit"], flash["cache_miss"], flash["output"]), (0.003, 0.15, 0.60))
        self.assertEqual((pro["cache_hit"], pro["cache_miss"], pro["output"]), (0.022, 0.66, 1.98))
        self.assertEqual(settings.DEEPSEEK_PEAK_MULTIPLIER, 2.0)
        self.assertEqual(settings.DEEPSEEK_PEAK_HOURS_UTC, "1-4,6-10")


class TestResolverUsesIt(unittest.TestCase):
    def setUp(self):
        from core.providers.resolver import resolver
        self.r = resolver

    def test_a_deepseek_call_is_priced_from_the_table_at_the_given_time(self):
        off = self.r.compute_call_cost("deepseek", "deepseek-flash", 1_000_000, 100_000, at=at(26, 14, 30))
        peak = self.r.compute_call_cost("deepseek", "deepseek-flash", 1_000_000, 100_000, at=at(26, 7, 30))
        self.assertAlmostEqual(off, 0.21, places=9)
        self.assertAlmostEqual(peak, 0.42, places=9)

    def test_the_cache_split_reaches_the_price(self):
        got = self.r.compute_call_cost("deepseek", "deepseek-flash", 1_000_000, 100_000, cached_tokens=800_000, at=at(26, 14))
        self.assertAlmostEqual(got, 0.0924, places=9)

    def test_without_a_time_it_is_priced_now(self):
        with patch.object(pricing, "is_peak", return_value=True) as peak:
            got = self.r.compute_call_cost("deepseek", "deepseek-flash", 1_000_000, 0)
        peak.assert_called_once_with(None)
        self.assertAlmostEqual(got, 0.30, places=9)

    def test_litellm_is_not_asked_for_a_model_in_the_table(self):
        import litellm
        with patch.object(litellm, "cost_per_token", side_effect=AssertionError("LiteLLM must not be used")):
            self.assertIsNotNone(self.r.compute_call_cost("deepseek", "deepseek-flash", 10, 10, at=at(26, 14)))

    def test_a_deepseek_model_not_in_the_table_still_goes_to_litellm(self):
        self.assertGreater(self.r.compute_call_cost("deepseek", "deepseek-chat", 1000, 100, at=at(26, 14)), 0)

    def test_other_providers_ignore_the_deepseek_schedule(self):
        a = self.r.compute_call_cost("groq", "openai/gpt-oss-20b", 3420, 24, at=at(26, 2))
        b = self.r.compute_call_cost("groq", "openai/gpt-oss-20b", 3420, 24, at=at(26, 14))
        self.assertEqual(a, b)
        self.assertGreater(a, 0)

    def test_no_tokens_is_still_no_cost(self):
        self.assertIsNone(self.r.compute_call_cost("deepseek", "deepseek-flash", 0, 0, at=at(26, 2)))


if __name__ == "__main__":
    unittest.main()
