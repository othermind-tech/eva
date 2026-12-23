"""
Clock-time schedules for daemons (P-17, 2026-12-06): core/daemons/schedule.py and everything that sets or reads the next run.

Decisions taken: simple choices and a cron line stored as one cron line; a missed time runs once, late, for the most recent
missed time within 7 days (older ones are dropped and recorded); the time zone is saved with the daemon; a clock that goes forward
runs a time that does not exist once, at the next valid time, and one that goes back runs it once; at least an hour between runs
through the API, a minute through the agent; a fixed start delay per daemon.
"""
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import config.settings as settings
from api import daemons as api
from core.daemons import schedule as sch
from core.daemons.registry import daemon_registry
from core.daemons.run_queue import run_queue
from core.daemons.scheduler import DaemonScheduler
from core.db.models import DaemonConfig, User
from core.db.session import AsyncSessionLocal

BACKEND = Path(__file__).resolve().parent.parent
UTC = timezone.utc


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def _uid(prefix="sc"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def stamp(dt):
    return dt.astimezone(UTC).strftime("%m-%d %H:%M")


# ---------------------------------------------------------------------------------------------------------------------
# 1. the rules, with no database
# ---------------------------------------------------------------------------------------------------------------------

class TestLine(unittest.TestCase):

    def test_five_fields_and_one_space_between_them(self):
        self.assertEqual(sch.normalise_line("  30   8 * *  1-5 "), "30 8 * * 1-5")

    def test_anything_but_five_fields_is_refused_a_sixth_would_be_seconds(self):
        for line in ("", "* * * *", "0 9 * * * *", "*/15 0 9 * * *"):
            with self.assertRaises(sch.ScheduleError) as err:
                sch.check(line, "UTC", min_gap_seconds=0)
            self.assertIn("5 fields", str(err.exception))

    def test_a_bad_field_says_which(self):
        with self.assertRaises(sch.ScheduleError) as err:
            sch.check("61 * * * *", "UTC", min_gap_seconds=0)
        self.assertIn("Bad minute", str(err.exception))
        with self.assertRaises(sch.ScheduleError) as err:
            sch.check("0 9 31 2 *", "UTC", min_gap_seconds=0)
        self.assertIn("day-of-month", str(err.exception))

    def test_an_unknown_zone_is_refused(self):
        with self.assertRaises(sch.ScheduleError) as err:
            sch.check("0 9 * * *", "Mars/Olympus", min_gap_seconds=0)
        self.assertIn("not a known time zone", str(err.exception))

    def test_a_line_that_never_matches_is_refused(self):
        with self.assertRaises(sch.ScheduleError) as err:
            sch.check("* * */20 * 1L", "UTC", min_gap_seconds=0)
        self.assertIn("never runs", str(err.exception))

    def test_what_is_offered_works(self):
        for line in ("0 9 * * 1-5", "30 8 * * MON", "0 9 1 * *", "0 17 * * 5L", "0 9 * * MON#2", "0 9 L * *", "0 */6 * * *", "0 9 1,15 jan,jul *"):
            self.assertEqual(sch.check(line, "Europe/London", min_gap_seconds=3600)[1], "Europe/London", line)

    def test_a_line_must_not_run_more_often_than_the_floor_and_says_how_often_it_does(self):
        with self.assertRaises(sch.ScheduleError) as err:
            sch.check("*/30 * * * *", "UTC", min_gap_seconds=3600)
        self.assertIn("every 30 minutes", str(err.exception))
        self.assertIn("1 hour", str(err.exception))
        with self.assertRaises(sch.ScheduleError):
            sch.check("* * * * *", "UTC", min_gap_seconds=3600)
        sch.check("0 * * * *", "UTC", min_gap_seconds=3600)                    # hourly is the floor itself
        sch.check("* * * * *", "UTC", min_gap_seconds=60)                      # what the agent may set
        with self.assertRaises(sch.ScheduleError):
            sch.check("* * * * *", "UTC", min_gap_seconds=120)

    def test_a_short_gap_that_only_shows_after_the_first_two_runs_is_found(self):
        # from 15 Jun 09:01: runs on 15 Jun 09:05, 15 Jul 09:00 (a month later), then 15 Jul 09:05 (five minutes after that)
        with self.assertRaises(sch.ScheduleError):
            sch.check("0,5 9 15 * *", "UTC", min_gap_seconds=3600, now=utc(2027, 6, 15, 9, 1))

    def test_the_shortest_gap_is_found_even_when_the_line_is_irregular(self):
        with self.assertRaises(sch.ScheduleError):
            sch.check("0,10 9 * * *", "UTC", min_gap_seconds=3600)             # two runs ten minutes apart, once a day


class TestWhenNext(unittest.TestCase):

    def test_a_weekday_morning_in_new_york_across_a_weekend(self):
        # Friday 9 Jul 2027 09:00 EDT is 13:00Z; the next one after it is Monday
        got = sch.next_times("0 9 * * 1-5", "America/New_York", utc(2027, 7, 9, 13, 0), 3)
        self.assertEqual([stamp(d) for d in got], ["07-12 13:00", "07-13 13:00", "07-14 13:00"])

    def test_it_is_strictly_after_and_strictly_before(self):
        now = utc(2027, 6, 10, 9, 0)
        self.assertEqual(sch.next_after("0 9 * * *", "UTC", now), utc(2027, 6, 11, 9, 0))
        self.assertEqual(sch.previous_before("0 9 * * *", "UTC", now), utc(2027, 6, 9, 9, 0))

    def test_the_most_recent_missed_time(self):
        self.assertEqual(stamp(sch.previous_before("0 9 * * 1-5", "Europe/London", utc(2027, 6, 13, 12, 0))), "06-11 08:00")   # Sunday: Friday
        self.assertEqual(stamp(sch.previous_before("0 9 1 * *", "UTC", utc(2027, 6, 10, 15, 0))), "06-01 09:00")
        self.assertEqual(stamp(sch.previous_before("0 17 * * 5L", "UTC", utc(2027, 6, 10, 15, 0))), "05-28 17:00")           # last Friday of May

    def test_day_of_month_and_day_of_week_together_mean_either(self):
        got = sch.next_times("0 9 1 * MON", "UTC", utc(2027, 6, 1, 0, 0), 4)
        self.assertEqual([stamp(d) for d in got], ["06-01 09:00", "06-07 09:00", "06-14 09:00", "06-21 09:00"])

    def test_clocks_going_forward_a_time_that_does_not_exist_runs_once_at_the_next_valid_time(self):
        # London, 28 Mar 2027: 01:00 became 02:00, so 01:30 does not exist that day
        got = sch.next_times("30 1 * * *", "Europe/London", utc(2027, 3, 26, 12, 0), 4)
        self.assertEqual([stamp(d) for d in got], ["03-27 01:30", "03-28 01:00", "03-29 00:30", "03-30 00:30"])   # 01:00Z = 02:00 BST, once

    def test_clocks_going_back_a_time_that_happens_twice_runs_once(self):
        # London, 31 Oct 2027: 02:00 became 01:00, so 01:30 happens twice
        got = sch.next_times("30 1 * * *", "Europe/London", utc(2027, 10, 29, 12, 0), 4)
        self.assertEqual([stamp(d) for d in got], ["10-30 00:30", "10-31 00:30", "11-01 01:30", "11-02 01:30"])        # not 01:30Z as well

    def test_an_hourly_line_runs_in_every_real_hour_when_clocks_go_back(self):
        got = sch.next_times("0 * * * *", "Europe/London", utc(2027, 10, 30, 22, 0), 6)
        self.assertEqual([stamp(d) for d in got], ["10-30 23:00", "10-31 00:00", "10-31 01:00", "10-31 02:00", "10-31 03:00", "10-31 04:00"])

    def test_the_words(self):
        self.assertEqual(sch.explain("0 9 * * 1-5", "Europe/London"), "At 09:00 on Monday through Friday (Europe/London)")
        self.assertIn("last Friday", sch.explain("0 17 * * 5L", "UTC"))
        self.assertEqual(sch.explain("not a line", None), "not a line")


class TestDefaultZone(unittest.TestCase):
    """The zone of a schedule when none is named: the profile's, else the computer's, else UTC."""

    def test_the_profile_comes_first(self):
        with patch.object(sch, "computer_timezone", return_value="Europe/Paris"):
            self.assertEqual(sch.default_timezone("Asia/Kolkata"), "Asia/Kolkata")

    def test_then_the_computer(self):
        with patch.object(sch, "computer_timezone", return_value="Europe/Paris"):
            self.assertEqual(sch.default_timezone(None), "Europe/Paris")
            self.assertEqual(sch.default_timezone("  "), "Europe/Paris")

    def test_then_utc(self):
        with patch.object(sch, "computer_timezone", return_value=None):
            self.assertEqual(sch.default_timezone(None), "UTC")

    def test_a_profile_zone_that_is_not_a_zone_is_skipped(self):
        with patch.object(sch, "computer_timezone", return_value="Europe/Paris"):
            self.assertEqual(sch.default_timezone("Mars/Base"), "Europe/Paris")
        with patch.object(sch, "computer_timezone", return_value=None):
            self.assertEqual(sch.default_timezone("Mars/Base"), "UTC")

    def test_the_computers_zone_is_read_for_real_and_is_a_zone_zoneinfo_knows(self):
        name = sch.computer_timezone()
        self.assertTrue(name is None or ZoneInfo(name) is not None)
        self.assertIsNotNone(name, "tzlocal should name this computer's zone")

    def test_a_zone_that_cannot_be_read_or_used_is_none_not_an_error(self):
        import tzlocal
        with patch.object(tzlocal, "get_localzone_name", side_effect=RuntimeError("no zone")):
            self.assertIsNone(sch.computer_timezone())
        with patch.object(tzlocal, "get_localzone_name", return_value="Not/AZone"):
            self.assertIsNone(sch.computer_timezone())


class TestStartDelay(unittest.TestCase):

    def test_it_is_fixed_per_daemon_and_within_the_setting(self):
        ids = [_uid() for _ in range(40)]
        delays = [sch.start_delay_seconds(i) for i in ids]
        self.assertEqual(delays, [sch.start_delay_seconds(i) for i in ids])                      # the same every time
        self.assertTrue(all(0 <= d <= settings.DAEMON_SCHEDULE_JITTER_SECONDS for d in delays))
        self.assertGreater(len(set(delays)), 10)                                                  # and they are spread out

    def test_zero_means_off(self):
        with patch.object(settings, "DAEMON_SCHEDULE_JITTER_SECONDS", 0):
            self.assertEqual(sch.start_delay_seconds("anything"), 0)

    def test_a_daemon_without_an_id_has_none(self):
        self.assertEqual(sch.start_delay_seconds(None), 0)


def _row(**kw):
    base = dict(id="d-1", schedule_cron=None, schedule_timezone=None, run_interval_seconds=None, next_run_at=None, lifecycle_status="idle")
    base.update(kw)
    return SimpleNamespace(**base)


class TestNextRunFor(unittest.TestCase):

    def test_interval_schedule_and_manual(self):
        now = utc(2027, 6, 10, 15, 0)
        self.assertEqual(sch.next_run_for(_row(run_interval_seconds=600), now), now + timedelta(seconds=600))
        self.assertIsNone(sch.next_run_for(_row(), now))
        due = sch.next_run_for(_row(schedule_cron="0 9 * * *", schedule_timezone="UTC"), now)
        delay = sch.start_delay_seconds("d-1")
        self.assertEqual(due, utc(2027, 6, 11, 9, 0) + timedelta(seconds=delay))

    def test_is_automatic(self):
        self.assertTrue(sch.is_automatic(_row(run_interval_seconds=60)))
        self.assertTrue(sch.is_automatic(_row(schedule_cron="0 9 * * *")))
        self.assertFalse(sch.is_automatic(_row()))


class TestCatchUp(unittest.TestCase):
    """A clock-scheduled daemon found due: on time, a catch-up (once, for the most recent missed time) or too old (dropped)."""

    def row(self, due_at, **kw):
        return _row(schedule_cron="0 9 * * *", schedule_timezone="UTC", next_run_at=due_at, **kw)

    def test_a_run_within_a_few_minutes_of_its_time_is_on_time(self):
        now = utc(2027, 6, 10, 9, 3)
        self.assertEqual(sch.catch_up_decision(self.row(utc(2027, 6, 10, 9, 1)), now).kind, "on_time")

    def test_eva_was_closed_for_the_morning(self):
        now = utc(2027, 6, 10, 14, 0)
        got = sch.catch_up_decision(self.row(utc(2027, 6, 10, 9, 1)), now)
        self.assertEqual((got.kind, got.late_seconds, got.missed_at), ("catch_up", 5 * 3600, utc(2027, 6, 10, 9, 0)))

    def test_days_missed_run_once_for_the_most_recent_time_not_each(self):
        now = utc(2027, 6, 10, 14, 0)                      # closed since the 5th: five 09:00 times missed
        got = sch.catch_up_decision(self.row(utc(2027, 6, 5, 9, 1)), now)
        self.assertEqual((got.kind, got.missed_at), ("catch_up", utc(2027, 6, 10, 9, 0)))

    def test_what_was_missed_longer_ago_than_the_window_is_dropped(self):
        row = _row(schedule_cron="0 9 1 * *", schedule_timezone="UTC", next_run_at=utc(2027, 5, 1, 9, 1))
        now = utc(2027, 5, 20, 12, 0)                      # the 1st of May was 19 days ago
        got = sch.catch_up_decision(row, now)
        self.assertEqual((got.kind, got.missed_at), ("too_old", utc(2027, 5, 1, 9, 0)))

    def test_the_window_is_a_setting(self):
        row = _row(schedule_cron="0 9 * * *", schedule_timezone="UTC", next_run_at=utc(2027, 6, 6, 9, 1))
        now = utc(2027, 6, 10, 10, 0)
        self.assertEqual(sch.catch_up_decision(row, now).kind, "catch_up")
        with patch.object(settings, "DAEMON_CATCH_UP_WINDOW_DAYS", 0):
            self.assertEqual(sch.catch_up_decision(row, now).kind, "too_old")

    def test_a_retry_is_not_a_catch_up(self):
        self.assertEqual(sch.catch_up_decision(self.row(utc(2027, 6, 10, 9, 1), lifecycle_status="retrying"), utc(2027, 6, 10, 14, 0)).kind, "on_time")

    def test_an_interval_daemon_is_never_a_catch_up(self):
        row = _row(run_interval_seconds=3600, next_run_at=utc(2027, 6, 1, 9, 0))
        self.assertEqual(sch.catch_up_decision(row, utc(2027, 6, 10, 14, 0)).kind, "on_time")

    def test_a_manual_daemon_is_never_a_catch_up(self):
        self.assertEqual(sch.catch_up_decision(_row(next_run_at=utc(2027, 6, 1, 9, 0)), utc(2027, 6, 10, 14, 0)).kind, "on_time")


class TestSkips(unittest.TestCase):

    def test_the_same_slot_and_reason_is_noted_once(self):
        slot = utc(2027, 6, 10, 9, 0)
        first = sch.add_skip(None, sch.SKIP_PREVIOUS_RUN_GOING, slot)
        self.assertEqual(len(first), 1)
        self.assertEqual((first[0]["reason"], first[0]["slot"]), (sch.SKIP_PREVIOUS_RUN_GOING, slot.isoformat()))
        self.assertIsNone(sch.add_skip(first, sch.SKIP_PREVIOUS_RUN_GOING, slot))
        self.assertEqual(len(sch.add_skip(first, sch.SKIP_MISSED_TOO_LONG_AGO, slot)), 2)             # another reason: another note
        self.assertEqual(len(sch.add_skip(first, sch.SKIP_PREVIOUS_RUN_GOING, slot + timedelta(days=1))), 2)

    def test_only_the_last_few_are_kept(self):
        entries = None
        for day in range(1, 16):
            entries = sch.add_skip(entries, sch.SKIP_PREVIOUS_RUN_GOING, utc(2027, 6, day, 9, 0))
        self.assertEqual(len(entries), sch.MAX_SKIPS_KEPT)
        self.assertTrue(entries[-1]["slot"].startswith("2027-06-15"))


# ---------------------------------------------------------------------------------------------------------------------
# 2. the registry (a real database)
# ---------------------------------------------------------------------------------------------------------------------

class Base(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        run_queue._running.clear()
        run_queue._waiting.clear()
        self.user, self.name = _uid("u"), _uid("d")
        self.auth = {"user_id": self.user}
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@t.local", username=self.user, password_hash="x"))
            await db.commit()

    async def asyncTearDown(self):
        for run in list(run_queue._running.values()):
            if run.task is not None and not run.task.done():
                run.task.cancel()
        run_queue._running.clear()
        run_queue._waiting.clear()

    async def make(self, **data):
        return await daemon_registry.upsert(self.user, {"name": self.name, **data})

    async def get(self):
        return await daemon_registry.get(self.user, self.name)

    async def set_columns(self, **cols):
        async with AsyncSessionLocal() as db:
            row = await db.get(DaemonConfig, (await self.get()).id)
            for k, v in cols.items():
                setattr(row, k, v)
            await db.commit()


class TestRegistry(Base):

    async def test_a_new_daemon_with_a_schedule(self):
        row = await self.make(schedule_cron="30 8 * * 1-5", schedule_timezone="Europe/London")
        self.assertEqual((row.schedule_cron, row.schedule_timezone, row.run_interval_seconds), ("30 8 * * 1-5", "Europe/London", None))
        # the next run is a clock time (plus the daemon's fixed delay), in the future, on a weekday morning in London
        local = row.next_run_at.replace(tzinfo=UTC) - timedelta(seconds=sch.start_delay_seconds(row.id))
        self.assertGreater(row.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))
        self.assertEqual(local, sch.next_after("30 8 * * 1-5", "Europe/London", local - timedelta(seconds=1)))

    async def test_the_line_is_normalised_and_checked_when_saved(self):
        self.assertEqual((await self.make(schedule_cron="  0   9 * * * ", schedule_timezone="UTC")).schedule_cron, "0 9 * * *")
        with self.assertRaises(ValueError):
            await daemon_registry.upsert(self.user, {"name": _uid("d"), "schedule_cron": "0 9 * * * *"})
        with self.assertRaises(ValueError):
            await daemon_registry.upsert(self.user, {"name": _uid("d"), "schedule_cron": "0 9 * * *", "schedule_timezone": "Mars/Base"})

    async def test_an_interval_and_a_schedule_together_are_refused(self):
        with self.assertRaises(ValueError):
            await self.make(schedule_cron="0 9 * * *", run_interval_seconds=600)
        await self.make(run_interval_seconds=600)
        with self.assertRaises(ValueError):
            await self.make(schedule_cron="0 9 * * *", run_interval_seconds=600)

    async def test_switching_from_an_interval_to_a_schedule_and_back(self):
        row = await self.make(run_interval_seconds=600)
        self.assertIsNotNone(row.next_run_at)
        row = await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")                 # a schedule replaces the interval
        self.assertEqual((row.run_interval_seconds, row.schedule_cron), (None, "0 9 * * *"))
        self.assertGreater(row.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))
        row = await self.make(run_interval_seconds=900)                                           # an interval replaces the schedule
        self.assertEqual((row.run_interval_seconds, row.schedule_cron, row.schedule_timezone), (900, None, None))
        row = await self.make(run_interval_seconds=None)                                          # null: manual only
        self.assertEqual((row.run_interval_seconds, row.schedule_cron, row.next_run_at), (None, None, None))

    async def test_a_full_save_from_the_api_clears_what_is_null(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        row = await self.make(schedule_cron=None, schedule_timezone=None, run_interval_seconds=None)
        self.assertEqual((row.schedule_cron, row.run_interval_seconds, row.next_run_at), (None, None, None))

    async def test_an_unrelated_save_leaves_the_schedule_alone(self):
        before = await self.make(schedule_cron="0 9 * * *", schedule_timezone="Asia/Kolkata")
        row = await self.make(description="x")
        self.assertEqual((row.schedule_cron, row.schedule_timezone, row.next_run_at), (before.schedule_cron, "Asia/Kolkata", before.next_run_at))
        paused = await self.make(enabled=False)                                                   # a pause is such a save
        self.assertEqual(paused.schedule_cron, "0 9 * * *")

    async def test_a_changed_zone_moves_the_next_run(self):
        a = await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        b = await self.make(schedule_timezone="Asia/Kolkata")
        self.assertNotEqual(a.next_run_at, b.next_run_at)
        self.assertEqual(b.schedule_cron, "0 9 * * *")

    async def test_success_cancel_and_project_resume_set_the_next_clock_time_not_now_plus_a_period(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC", project_id="p-1")
        for step in ("success", "cancelled", "project"):
            await self.set_columns(next_run_at=utc(2020, 1, 1))
            if step == "success":
                await daemon_registry.record_success(self.user, self.name)
            elif step == "cancelled":
                await daemon_registry.record_cancelled(self.user, self.name)
            else:
                await self.set_columns(enabled=False, lifecycle_status="project_paused")
                await daemon_registry.resume_for_project(self.user, "p-1")
            row = await self.get()
            due = row.next_run_at.replace(tzinfo=UTC) - timedelta(seconds=sch.start_delay_seconds(row.id))
            self.assertEqual((step, due.hour, due.minute), (step, 9, 0))
            self.assertGreater(row.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))

    async def test_a_failure_retries_with_backoff_then_the_schedule_carries_on(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC", retry_delay_seconds=60)
        await daemon_registry.record_failure(self.user, self.name, "boom")
        row = await self.get()
        self.assertEqual(row.lifecycle_status, "retrying")
        self.assertLess((row.next_run_at.replace(tzinfo=UTC) - datetime.now(UTC)).total_seconds(), 120)      # the retry is soon
        await daemon_registry.record_success(self.user, self.name)
        row = await self.get()
        self.assertEqual(row.lifecycle_status, "idle")
        self.assertGreater((row.next_run_at.replace(tzinfo=UTC) - datetime.now(UTC)).total_seconds(), 0)      # and then the schedule

    async def test_the_scheduler_finds_a_clock_scheduled_daemon_when_it_is_due(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        self.assertNotIn(self.name, [d.name for d in await daemon_registry.list_due()])
        await self.set_columns(next_run_at=utc(2020, 1, 1))
        self.assertIn(self.name, [d.name for d in await daemon_registry.list_due()])
        await self.set_columns(enabled=False)
        self.assertNotIn(self.name, [d.name for d in await daemon_registry.list_due()])

    async def test_a_manual_daemon_is_never_due(self):
        await self.make()
        await self.set_columns(next_run_at=utc(2020, 1, 1))
        self.assertNotIn(self.name, [d.name for d in await daemon_registry.list_due()])

    async def test_a_skip_is_noted_once_per_slot(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        slot = utc(2027, 6, 10, 9, 0)
        self.assertTrue(await daemon_registry.note_skip(self.user, self.name, sch.SKIP_PREVIOUS_RUN_GOING, slot))
        self.assertFalse(await daemon_registry.note_skip(self.user, self.name, sch.SKIP_PREVIOUS_RUN_GOING, slot))
        self.assertEqual(len((await self.get()).recent_skips), 1)

    async def test_dropping_a_missed_turn_records_it_and_sets_the_next_one(self):
        await self.make(schedule_cron="0 9 1 * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=utc(2020, 1, 1))
        await daemon_registry.drop_missed_turn(self.user, self.name, utc(2020, 1, 1, 9, 0))
        row = await self.get()
        self.assertEqual(row.recent_skips[-1]["reason"], sch.SKIP_MISSED_TOO_LONG_AGO)
        self.assertGreater(row.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))


# ---------------------------------------------------------------------------------------------------------------------
# 3. the scheduler's turn
# ---------------------------------------------------------------------------------------------------------------------

class Held:
    """
    Stands in for run_daemon: a run for `user` is recorded and held until released. A poll also starts any due daemon that
    another test left in the shared database; those finish at once and are not counted.
    """

    def __init__(self, user):
        self.user = user
        self.started, self.gates = [], {}

    async def __call__(self, daemon, execution_id=None, override_trigger=None):
        if daemon.user_id != self.user:
            return {"success": True}
        self.started.append(execution_id)
        gate = self.gates.setdefault(execution_id, asyncio.Event())
        await gate.wait()
        return {"success": True}


class TestSchedulerTurn(Base):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.held = Held(self.user)
        patcher = patch("core.daemons.runner.run_daemon", new=self.held)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.feed = []

        async def publish(user_id, payload):
            self.feed.append((user_id, payload))
        from core.broker.local_broker import local_broker
        p2 = patch.object(local_broker, "publish_event", new=publish)
        p2.start()
        self.addCleanup(p2.stop)

    async def until(self, cond, what):
        for _ in range(300):
            if cond():
                return
            await asyncio.sleep(0.01)
        self.fail(f"never happened: {what}")

    async def release_all(self):
        for gate in self.held.gates.values():
            gate.set()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if all(r.task is None or r.task.done() for r in run_queue._running.values()):
                break

    def starts(self):
        return [p for u, p in self.feed if u == self.user and p.get("event") == "daemon.triggered"]

    async def test_a_run_for_a_time_missed_while_eva_was_closed_says_how_late_it_is(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(hours=30))
        await DaemonScheduler()._poll()
        await self.until(lambda: self.starts(), "the start")
        event = self.starts()[0]
        self.assertEqual(event["source"], "schedule")
        self.assertGreater(event["late_seconds"], 300)
        self.assertEqual((await self.get()).last_run_late_seconds, event["late_seconds"])
        self.assertEqual(len(self.held.started), 1)                              # one run, not one per missed day
        await self.release_all()

    async def test_a_run_on_time_has_no_late_marker_and_clears_the_last_one(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(hours=30))
        await DaemonScheduler()._poll()
        await self.until(lambda: self.starts(), "the catch-up")
        await self.release_all()
        self.assertIsNotNone((await self.get()).last_run_late_seconds)
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(seconds=20))
        self.feed.clear()
        await DaemonScheduler()._poll()
        await self.until(lambda: self.starts(), "the next start")
        self.assertNotIn("late_seconds", self.starts()[0])
        self.assertIsNone((await self.get()).last_run_late_seconds)
        await self.release_all()

    async def test_a_time_missed_beyond_the_window_does_not_run_and_is_recorded(self):
        await self.make(schedule_cron="0 9 1 * *", schedule_timezone="UTC")
        due = datetime.now(UTC) - timedelta(days=40)
        await self.set_columns(next_run_at=due)
        with patch.object(settings, "DAEMON_CATCH_UP_WINDOW_DAYS", 0):          # the last 1st may be 5 days ago today: pin the window
            await DaemonScheduler()._poll()
            await asyncio.sleep(0.2)
        self.assertEqual(self.held.started, [])
        row = await self.get()
        self.assertEqual(row.recent_skips[-1]["reason"], sch.SKIP_MISSED_TOO_LONG_AGO)
        self.assertGreater(row.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))
        self.assertEqual(row.lifecycle_status, "idle")

    async def test_a_turn_skipped_because_the_last_run_is_still_going_is_noted_once(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await run_queue.submit(await self.get(), "manual")                      # a run is going
        await self.until(lambda: self.held.started, "the run")
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(seconds=30))
        for _ in range(3):
            await DaemonScheduler()._poll()
            await asyncio.sleep(0.1)
        self.assertEqual(len(self.held.started), 1)
        skips = (await self.get()).recent_skips
        self.assertEqual([s["reason"] for s in skips], [sch.SKIP_PREVIOUS_RUN_GOING])
        await self.release_all()

    async def test_while_a_scheduled_run_goes_the_next_run_is_the_next_time_not_the_one_that_started_it(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(seconds=20))
        await DaemonScheduler()._poll()
        await self.until(lambda: self.held.started, "the run")
        row = await self.get()
        self.assertEqual(row.lifecycle_status, "running")
        self.assertGreater(row.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))             # not the past
        due = row.next_run_at.replace(tzinfo=UTC) - timedelta(seconds=sch.start_delay_seconds(row.id))
        self.assertEqual((due.hour, due.minute), (9, 0))                                        # the next 09:00
        await self.release_all()

    async def test_the_polls_during_a_long_scheduled_run_note_no_skip_for_the_time_that_started_it(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(seconds=20))
        for _ in range(4):
            await DaemonScheduler()._poll()
            await asyncio.sleep(0.1)
        self.assertEqual(len(self.held.started), 1)
        self.assertIsNone((await self.get()).recent_skips)
        await self.release_all()

    async def test_a_scheduled_time_that_is_due_while_a_run_started_by_hand_goes_is_a_real_skip(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        slot = datetime.now(UTC) - timedelta(seconds=30)
        await self.set_columns(next_run_at=slot)                                                # due, and a manual run starts at that moment
        await run_queue.submit(await self.get(), "manual")
        await self.until(lambda: self.held.started, "the manual run")
        await DaemonScheduler()._poll()
        await asyncio.sleep(0.2)
        skips = (await self.get()).recent_skips
        self.assertEqual([s["reason"] for s in skips], [sch.SKIP_PREVIOUS_RUN_GOING])
        self.assertEqual(len(self.held.started), 1)
        await self.release_all()

    async def test_two_looks_at_the_same_overdue_time_start_one_run_and_note_no_skip(self):
        # the scheduler found the daemon due twice (two polls before the first start moved the next run on): one run, no skip
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(seconds=20))
        seen_by_both = await self.get()                                                         # the same stale snapshot
        scheduler = DaemonScheduler()
        tasks = [asyncio.create_task(scheduler._fire(seen_by_both)) for _ in range(3)]
        await self.until(lambda: self.held.started, "the run")
        await asyncio.sleep(0.3)
        self.assertEqual(len(self.held.started), 1)
        self.assertIsNone((await self.get()).recent_skips)
        await self.release_all()
        await asyncio.gather(*tasks)

    async def test_a_time_that_comes_while_the_last_run_still_goes_is_noted_once_as_skipped(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(seconds=20))
        await DaemonScheduler()._poll()
        await self.until(lambda: self.held.started, "the run")
        slot = datetime.now(UTC) - timedelta(seconds=5)
        await self.set_columns(next_run_at=slot)                                                # the next time arrives, the run still goes
        for _ in range(3):
            await DaemonScheduler()._poll()
            await asyncio.sleep(0.1)
        skips = (await self.get()).recent_skips
        self.assertEqual([(x["reason"], x["slot"][:19]) for x in skips], [(sch.SKIP_PREVIOUS_RUN_GOING, slot.isoformat()[:19])])
        self.assertEqual(len(self.held.started), 1)
        await self.release_all()

    async def test_an_interval_daemon_is_advanced_at_a_scheduled_start_too(self):
        await self.make(run_interval_seconds=3600)
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(seconds=20))
        await DaemonScheduler()._poll()
        await self.until(lambda: self.held.started, "the run")
        left = (await self.get()).next_run_at.replace(tzinfo=UTC) - datetime.now(UTC)
        self.assertTrue(timedelta(minutes=58) < left <= timedelta(minutes=60), left)
        await self.release_all()

    async def test_a_manual_start_leaves_the_next_scheduled_time_alone(self):
        await self.make(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(next_run_at=datetime.now(UTC) + timedelta(minutes=5))           # a time a scheduled start would not give
        before = (await self.get()).next_run_at
        await run_queue.submit(await self.get(), "manual")
        await self.until(lambda: self.held.started, "the run")
        self.assertEqual((await self.get()).next_run_at, before)
        await self.release_all()

    async def test_an_interval_daemon_is_unchanged(self):
        await self.make(run_interval_seconds=3600)
        await self.set_columns(next_run_at=datetime.now(UTC) - timedelta(days=3))
        await DaemonScheduler()._poll()
        await self.until(lambda: self.starts(), "the start")
        self.assertNotIn("late_seconds", self.starts()[0])
        self.assertEqual((await self.get()).recent_skips, None)
        await self.release_all()


# ---------------------------------------------------------------------------------------------------------------------
# 4. the API
# ---------------------------------------------------------------------------------------------------------------------

class TestApi(Base):

    def body(self, **kw):
        return api.DaemonConfigRequest(name=self.name, **kw)

    async def post(self, **kw):
        return await api.upsert_daemon(self.body(**kw), auth=self.auth)

    async def status_of(self, **kw):
        try:
            await self.post(**kw)
        except Exception as exc:          # HTTPException
            return getattr(exc, "status_code", None), str(getattr(exc, "detail", exc))
        return 200, ""

    async def test_a_schedule_is_saved_and_answered_with_words_the_zone_and_the_next_run(self):
        out = await self.post(schedule_cron="30 8 * * 1-5", schedule_timezone="Europe/London")
        self.assertEqual((out.schedule_cron, out.schedule_timezone, out.run_interval_seconds), ("30 8 * * 1-5", "Europe/London", None))
        self.assertEqual(out.schedule_text, "At 08:30 on Monday through Friday (Europe/London)")
        self.assertGreater(out.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))
        self.assertEqual((out.last_run_late_seconds, out.recent_skips), (None, None))

    async def test_the_zone_comes_from_the_daemon_then_the_profile_then_utc(self):
        with patch("api.daemons._profile_timezone", return_value="Asia/Kolkata"):
            out = await self.post(schedule_cron="0 9 * * *")
        self.assertEqual(out.schedule_timezone, "Asia/Kolkata")
        with patch("api.daemons._profile_timezone", return_value="America/New_York"):
            out = await self.post(schedule_cron="0 10 * * *")                      # the daemon keeps the zone it was saved with
        self.assertEqual(out.schedule_timezone, "Asia/Kolkata")
        other = _uid("d")
        with patch("api.daemons._profile_timezone", return_value=None), patch.object(sch, "computer_timezone", return_value="Europe/Paris"):
            out = await api.upsert_daemon(api.DaemonConfigRequest(name=other, schedule_cron="0 9 * * *"), auth=self.auth)
        self.assertEqual(out.schedule_timezone, "Europe/Paris")                          # no profile zone: the computer's
        third = _uid("d")
        with patch("api.daemons._profile_timezone", return_value=None), patch.object(sch, "computer_timezone", return_value=None):
            out = await api.upsert_daemon(api.DaemonConfigRequest(name=third, schedule_cron="0 9 * * *"), auth=self.auth)
        self.assertEqual(out.schedule_timezone, "UTC")                                   # neither: UTC

    async def test_the_api_refuses_more_often_than_once_an_hour(self):
        code, detail = await self.status_of(schedule_cron="*/15 * * * *")
        self.assertEqual(code, 422)
        self.assertIn("every 15 minutes", detail)
        self.assertEqual((await self.status_of(schedule_cron="0 * * * *"))[0], 200)

    async def test_the_floor_is_a_setting(self):
        with patch.object(settings, "DAEMON_SCHEDULE_MIN_GAP_SECONDS", 900):
            self.assertEqual((await self.status_of(schedule_cron="*/15 * * * *"))[0], 200)

    async def test_other_refusals_are_422_with_a_reason(self):
        for kw, text in (
            (dict(schedule_cron="0 9 * * * *"), "5 fields"),
            (dict(schedule_cron="0 9 * * *", schedule_timezone="Nope/Zone"), "not a known time zone"),
            (dict(schedule_cron="0 9 * * *", run_interval_seconds=600), "either an interval"),
            (dict(schedule_cron="61 9 * * *"), "Bad minute"),
        ):
            code, detail = await self.status_of(**kw)
            self.assertEqual(code, 422, kw)
            self.assertIn(text, detail)

    async def test_a_put_checks_it_too_and_a_full_save_can_clear_it(self):
        await self.post(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        with self.assertRaises(Exception) as err:
            await api.update_daemon(self.name, self.body(schedule_cron="*/5 * * * *"), auth=self.auth)
        self.assertEqual(err.exception.status_code, 422)
        out = await api.update_daemon(self.name, self.body(), auth=self.auth)        # nothing given: manual only
        self.assertEqual((out.schedule_cron, out.schedule_timezone, out.next_run_at), (None, None, None))

    async def test_clone_copies_the_schedule_disabled(self):
        await self.post(schedule_cron="0 9 * * *", schedule_timezone="Asia/Kolkata")
        out = await api.clone_daemon(self.name, api.DaemonCloneRequest(new_name=_uid("c")), auth=self.auth)
        self.assertEqual((out.schedule_cron, out.schedule_timezone, out.enabled), ("0 9 * * *", "Asia/Kolkata", False))

    async def test_resume_counts_from_now(self):
        await self.post(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await api.pause_daemon(self.name, auth=self.auth)
        await self.set_columns(next_run_at=utc(2020, 1, 1))
        await api.resume_daemon(self.name, auth=self.auth)
        row = await self.get()
        self.assertTrue(row.enabled)
        self.assertGreater(row.next_run_at.replace(tzinfo=UTC), datetime.now(UTC))        # not the old time: nothing runs for what was missed

    async def test_the_preview_shows_the_next_times_and_says_why_when_it_cannot_be_saved(self):
        ok = await api.preview_schedule(api.SchedulePreviewRequest(schedule_cron=" 0  9 * * 1-5 ", schedule_timezone="Europe/London", count=3), auth=self.auth)
        self.assertTrue(ok.valid)
        self.assertEqual((ok.schedule_cron, ok.schedule_timezone, ok.text), ("0 9 * * 1-5", "Europe/London", "At 09:00 on Monday through Friday (Europe/London)"))
        self.assertEqual(len(ok.next_runs), 3)
        self.assertTrue(all(d.astimezone(ZONE_LONDON).hour == 9 and d.astimezone(ZONE_LONDON).weekday() < 5 for d in ok.next_runs))
        bad = await api.preview_schedule(api.SchedulePreviewRequest(schedule_cron="*/5 * * * *"), auth=self.auth)
        self.assertFalse(bad.valid)
        self.assertIn("every 5 minutes", bad.error)
        self.assertEqual((bad.next_runs, bad.min_gap_seconds), ([], settings.DAEMON_SCHEDULE_MIN_GAP_SECONDS))

    async def test_the_preview_reads_the_line_in_the_same_zone_a_save_would_use(self):
        req = api.SchedulePreviewRequest(schedule_cron="0 9 * * *")
        with patch("api.daemons._profile_timezone", return_value="Asia/Kolkata"), patch.object(sch, "computer_timezone", return_value="Europe/Paris"):
            self.assertEqual((await api.preview_schedule(req, auth=self.auth)).schedule_timezone, "Asia/Kolkata")
        with patch("api.daemons._profile_timezone", return_value=None), patch.object(sch, "computer_timezone", return_value="Europe/Paris"):
            self.assertEqual((await api.preview_schedule(req, auth=self.auth)).schedule_timezone, "Europe/Paris")
        with patch("api.daemons._profile_timezone", return_value=None), patch.object(sch, "computer_timezone", return_value=None):
            self.assertEqual((await api.preview_schedule(req, auth=self.auth)).schedule_timezone, "UTC")

    async def test_a_listed_daemon_carries_the_new_fields(self):
        await self.post(schedule_cron="0 9 * * *", schedule_timezone="UTC")
        await self.set_columns(last_run_late_seconds=7200, recent_skips=[{"at": "x", "slot": "y", "reason": "previous_run_in_progress"}])
        listed = [d for d in await api.list_daemons(auth=self.auth) if d.name == self.name][0]
        self.assertEqual((listed.last_run_late_seconds, listed.recent_skips[0]["reason"]), (7200, "previous_run_in_progress"))


from zoneinfo import ZoneInfo  # noqa: E402
ZONE_LONDON = ZoneInfo("Europe/London")


# ---------------------------------------------------------------------------------------------------------------------
# 5. the agent's tools
# ---------------------------------------------------------------------------------------------------------------------

class TestAgentTools(Base):

    def tool(self, name):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        t = DefaultToolRegistry.all()[name]()
        t.execution = MagicMock()
        t.execution.user_id = self.user
        t.execution.dynamic_registry = None
        return t

    async def test_the_agent_creates_a_clock_schedule(self):
        out = (await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "30 8 * * 1-5", "schedule_timezone": "Europe/London"})).result
        self.assertTrue(out["created"], out)
        self.assertEqual((out["schedule_cron"], out["schedule_timezone"], out["run_interval_seconds"]), ("30 8 * * 1-5", "Europe/London", None))
        self.assertIn("At 08:30 on Monday through Friday (Europe/London)", out["message"])
        self.assertIsNotNone(out["next_run_at"])

    async def test_the_agent_may_set_a_schedule_the_api_would_refuse(self):
        out = (await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "*/10 * * * *", "schedule_timezone": "UTC"})).result
        self.assertTrue(out["created"], out)                                   # every 10 minutes: allowed for the agent (a minute is the floor)
        self.assertEqual((await self.status_of_api(schedule_cron="*/10 * * * *"))[0], 422)

    async def status_of_api(self, **kw):
        try:
            await api.upsert_daemon(api.DaemonConfigRequest(name=_uid("x"), **kw), auth=self.auth)
        except Exception as exc:
            return getattr(exc, "status_code", None), str(getattr(exc, "detail", exc))
        return 200, ""

    async def test_even_the_agent_has_a_floor(self):
        with patch.object(settings, "DAEMON_AGENT_SCHEDULE_MIN_GAP_SECONDS", 300):
            out = (await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "*/2 * * * *"})).result
        self.assertIn("error", out)
        self.assertIn("every 2 minutes", out["error"])

    async def test_both_an_interval_and_a_schedule_are_refused(self):
        out = (await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "0 9 * * *", "run_interval_seconds": 600})).result
        self.assertIn("not both", out["error"])
        self.assertIsNone(await self.get())

    async def test_a_sixth_field_is_not_seconds(self):
        out = (await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "*/15 0 9 * * *"})).result
        self.assertIn("5 fields", out["error"])

    async def test_without_a_profile_zone_the_agents_schedule_uses_the_computers_then_utc(self):
        with patch.object(sch, "computer_timezone", return_value="Europe/Paris"):
            out = (await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "0 9 * * *"})).result
        self.assertEqual(out["schedule_timezone"], "Europe/Paris")
        other = _uid("d")
        with patch.object(sch, "computer_timezone", return_value=None):
            out = (await self.tool("create_daemon_config").run({"name": other, "schedule_cron": "0 9 * * *"})).result
        self.assertEqual(out["schedule_timezone"], "UTC")

    async def test_the_zone_defaults_to_the_profile(self):
        from config.settings import _USER_SESSIONS
        _USER_SESSIONS[self.user] = {"user_timezone": "Asia/Kolkata", "provider": "p", "model": "m"}
        self.addCleanup(_USER_SESSIONS.pop, self.user, None)
        out = (await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "0 9 * * *"})).result
        self.assertEqual(out["schedule_timezone"], "Asia/Kolkata")

    async def test_editing_switches_between_an_interval_and_a_schedule_and_changes_only_what_is_given(self):
        await self.tool("create_daemon_config").run({"name": self.name, "run_interval_seconds": 600})
        out = (await self.tool("edit_daemon_config").run({"name": self.name, "schedule_cron": "0 9 * * *", "schedule_timezone": "UTC"})).result
        self.assertEqual((out["schedule_cron"], out["run_interval_seconds"]), ("0 9 * * *", None))
        out = (await self.tool("edit_daemon_config").run({"name": self.name, "schedule_timezone": "Asia/Kolkata"})).result       # only the zone
        self.assertEqual((out["schedule_cron"], out["schedule_timezone"]), ("0 9 * * *", "Asia/Kolkata"))
        out = (await self.tool("edit_daemon_config").run({"name": self.name, "description": "x"})).result
        self.assertEqual((out["schedule_cron"], out["schedule_timezone"]), ("0 9 * * *", "Asia/Kolkata"))
        out = (await self.tool("edit_daemon_config").run({"name": self.name, "run_interval_seconds": 900})).result
        self.assertEqual((out["run_interval_seconds"], out["schedule_cron"]), (900, None))

    async def test_get_shows_the_schedule_in_words_and_the_late_and_skip_notes(self):
        await self.tool("create_daemon_config").run({"name": self.name, "schedule_cron": "0 9 * * 1-5", "schedule_timezone": "UTC"})
        await self.set_columns(last_run_late_seconds=3600, recent_skips=[{"reason": "previous_run_in_progress"}])
        out = (await self.tool("get_daemon_config").run({"name": self.name})).result
        self.assertEqual(out["schedule_text"], "At 09:00 on Monday through Friday (UTC)")
        self.assertEqual((out["last_run_late_seconds"], out["recent_skips"][0]["reason"]), (3600, "previous_run_in_progress"))

    def test_the_approval_prompt_says_the_schedule_in_words(self):
        from tools.default.daemon_config_tools import CreateDaemonConfigTool, EditDaemonConfigTool
        for cls in (CreateDaemonConfigTool, EditDaemonConfigTool):
            note = cls.approval_note({"name": "x", "schedule_cron": "30 8 * * 1-5", "schedule_timezone": "Europe/London"})
            self.assertEqual(note, "Runs automatically: At 08:30 on Monday through Friday (Europe/London).")
            self.assertIsNone(cls.approval_note({"name": "x", "run_interval_seconds": 600}))

    def test_the_dispatcher_hands_that_note_to_the_approval(self):
        from core.tools.dispatcher import _tool_approval_note
        from tools.default.daemon_config_tools import CreateDaemonConfigTool

        class Plain:
            pass

        class Broken:
            @staticmethod
            def approval_note(args):
                raise RuntimeError("boom")

        self.assertIn("At 09:00", _tool_approval_note(CreateDaemonConfigTool, {"schedule_cron": "0 9 * * *"}))
        self.assertIsNone(_tool_approval_note(Plain, {"schedule_cron": "0 9 * * *"}))
        self.assertIsNone(_tool_approval_note(Broken, {}))                     # a note never stops a call


class TestApprovalNoteThroughTheDispatcher(unittest.IsolatedAsyncioTestCase):
    """The real dispatcher hands the tool's own words to the approval prompt (the prompt is patched: the test is the user)."""

    async def ask(self, tool_name, arguments):
        import core.execution.worker  # noqa: F401  (binds the real AgentEngine first)
        from unittest.mock import AsyncMock
        from config.settings import ToolApprovalMode, set_user_session
        from core.execution import execution_registry
        from core.execution.models import ExecutionStatus
        from core.execution.redis_registry import redis_execution_registry
        from core.tools.base import ToolResult
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        user = _uid("u")
        set_user_session(user, provider="openai", model="gpt-x", tool_approval_mode=ToolApprovalMode.ALWAYS_ASK.value)
        ex = await execution_registry.create_execution_record(
            conversation_id=_uid("conv"), user_id=user, session_id="", execution_mode="conversational", execution_id=_uid("ex"))
        ex.status = ExecutionStatus.RUNNING
        await redis_execution_registry.mark_execution_running(ex.execution_id)
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        prompts = AsyncMock(return_value=False)
        with patch("core.tools.dispatcher.gate_approval", new=prompts):
            await ToolDispatcher.execute_tool(call_id=_uid("call"), tool_name=tool_name, arguments=arguments,
                                              tool_classes=reg.all_tools(), execution_metadata={"execution": ex})
        return prompts

    async def test_a_daemon_with_a_schedule_asks_with_the_schedule_in_words(self):
        prompts = await self.ask("create_daemon_config", {"name": _uid("d"), "schedule_cron": "30 8 * * 1-5", "schedule_timezone": "Europe/London"})
        prompts.assert_awaited_once()
        self.assertEqual(prompts.await_args.kwargs["note"], "Runs automatically: At 08:30 on Monday through Friday (Europe/London).")
        self.assertEqual(prompts.await_args.kwargs["scope"], "tool")

    async def test_a_tool_with_nothing_to_say_asks_without_a_note(self):
        prompts = await self.ask("create_daemon_config", {"name": _uid("d"), "run_interval_seconds": 600})
        self.assertIsNone(prompts.await_args.kwargs["note"])


# ---------------------------------------------------------------------------------------------------------------------
# 6. the migration and the undo list
# ---------------------------------------------------------------------------------------------------------------------

class TestMigrationAndUndo(unittest.TestCase):

    def test_the_migration_adds_the_columns_and_takes_them_away_and_old_rows_stay_manual_or_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "m.db"
            env = dict(os.environ, DATABASE_URL="sqlite+aiosqlite:///" + db.as_posix(), EVA_LOG_DIR=tmp, EVA_CONFIG_DIR=tmp)

            def alembic(*args):
                p = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=240)
                self.assertEqual(p.returncode, 0, p.stderr[-800:])

            def columns():
                con = sqlite3.connect(str(db))
                try:
                    return {r[1] for r in con.execute("PRAGMA table_info(daemon_configs)")}
                finally:
                    con.close()

            alembic("upgrade", "0027")
            self.assertNotIn("schedule_cron", columns())
            con = sqlite3.connect(str(db))
            con.execute("INSERT INTO users (id, email, username, password_hash, created_at) VALUES ('u','u@t','u','x','2026-01-01')")
            con.execute("INSERT INTO daemon_configs (id, user_id, name, kind, max_steps, run_interval_seconds, enabled, lifecycle_status, "
                        "retry_on_failure, max_retries, retry_delay_seconds, failure_count, execution_mode, created_at) "
                        "VALUES ('d','u','old','standard',5,600,1,'idle',1,3,60,0,'agent','2026-01-01')")
            con.commit()
            con.close()
            alembic("upgrade", "0028")
            self.assertTrue({"schedule_cron", "schedule_timezone", "last_run_late_seconds", "recent_skips"} <= columns())
            con = sqlite3.connect(str(db))
            self.assertEqual(con.execute("SELECT run_interval_seconds, schedule_cron, recent_skips FROM daemon_configs").fetchall(), [(600, None, None)])
            con.close()
            alembic("downgrade", "0027")
            self.assertNotIn("schedule_cron", columns())

    def test_rewind_restores_the_schedule_with_a_daemon_edit(self):
        from core.restore import undo
        self.assertIn("schedule_cron", undo._DAEMON_FIELDS)
        self.assertIn("schedule_timezone", undo._DAEMON_FIELDS)


if __name__ == "__main__":
    unittest.main()
