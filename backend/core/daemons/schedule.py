# core/daemons/schedule.py
"""
Clock-time schedules for daemons (P-17, 2026-12-06).

A daemon runs either every N seconds (``run_interval_seconds``) or at clock times: a 5-field cron line and the IANA time zone it
is read in (``schedule_cron``, ``schedule_timezone``). The screen's choices (hourly, daily, weekdays, weekly, monthly) are written
as cron lines, so there is one mechanism. Decisions taken:

  * a time missed while EVA was closed runs ONCE, late, for the most recent missed time, if that is at most 7 days old; older
    ones are dropped; either way the turn is recorded (a catch-up says how late, a drop says why);
  * the time zone is saved with the daemon, so a schedule means the same thing tomorrow;
  * a clock that goes forward over the time runs it once, at the next valid time; a clock that goes back over it runs it once
    (cronsim follows Debian's cron; an hourly line runs in every real hour);
  * the API refuses a line that runs more often than once an hour; the agent tool may go down to a minute;
  * a fixed start delay per daemon (0 to 2 minutes, from its id), so schedules do not all fire on the minute.

This module is the one place that knows how to turn a daemon's settings into "when next": ``next_run_for`` is used wherever the
next run is set (save, success, cancel, project resume, resume), and by the catch-up decision of the scheduler.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cronsim import CronSim, CronSimError

import config.settings as _settings

logger = logging.getLogger(__name__)

FIELDS_HELP = "A schedule line has 5 fields: minute hour day-of-month month day-of-week (for example '30 8 * * 1-5')."
_SAMPLES = 20                       # occurrences looked at to find the shortest gap between two runs
MAX_SKIPS_KEPT = 10

SKIP_PREVIOUS_RUN_GOING = "previous_run_in_progress"
SKIP_MISSED_TOO_LONG_AGO = "missed_longer_than_window"


class ScheduleError(ValueError):
    """A schedule that cannot be saved; the message says why in words the screen can show."""


@dataclass(frozen=True)
class CatchUp:
    kind: str                       # "on_time" | "catch_up" | "too_old"
    late_seconds: int = 0           # catch_up: how late the run is against the most recent missed time
    missed_at: Optional[datetime] = None


def computer_timezone() -> Optional[str]:
    """The IANA name of this computer's time zone (tzlocal reads it, also on Windows), or None when it cannot be told."""
    try:
        import tzlocal  # noqa: PLC0415
        name = tzlocal.get_localzone_name()
        ZoneInfo(name)                                  # a name zoneinfo does not know is no use to a schedule
        return name
    except Exception as exc:  # noqa: BLE001 -- no zone is told rather than a wrong one
        logger.debug("The computer's time zone could not be read: %s", exc)
        return None


def default_timezone(profile_timezone: Optional[str] = None) -> str:
    """
    The zone of a schedule when the request names none and the daemon has none: the user's profile zone, else the computer's, else
    UTC. (A zone the profile holds that zoneinfo does not know is skipped.)
    """
    for candidate in ((profile_timezone or "").strip() or None, computer_timezone()):
        if candidate:
            try:
                ZoneInfo(candidate)
                return candidate
            except (ZoneInfoNotFoundError, ValueError, OSError):
                continue
    return "UTC"


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ScheduleError(f"'{name}' is not a known time zone (use a name like 'Europe/London' or 'Asia/Kolkata').") from exc


def normalise_line(cron: str) -> str:
    """One space between fields. Exactly 5 fields (cronsim would read a sixth as seconds; that is not offered)."""
    fields = (cron or "").split()
    if len(fields) != 5:
        raise ScheduleError(FIELDS_HELP)
    return " ".join(fields)


def _iterator(cron: str, tz: str, start: datetime, reverse: bool = False) -> CronSim:
    try:
        return CronSim(cron, _aware(start).astimezone(_zone(tz)), reverse=reverse)
    except CronSimError as exc:
        raise ScheduleError(f"The schedule line is not valid: {exc}. {FIELDS_HELP}") from exc


def next_after(cron: str, tz: str, after: datetime) -> Optional[datetime]:
    """The first run time strictly after ``after`` (aware UTC), or None if the line never matches again."""
    try:
        return next(_iterator(cron, tz, after)).astimezone(timezone.utc)
    except StopIteration:
        return None


def previous_before(cron: str, tz: str, before: datetime) -> Optional[datetime]:
    """The last run time strictly before ``before`` (aware UTC), or None."""
    try:
        return next(_iterator(cron, tz, before, reverse=True)).astimezone(timezone.utc)
    except StopIteration:
        return None


def next_times(cron: str, tz: str, after: datetime, count: int = 3) -> List[datetime]:
    """The next ``count`` run times (aware UTC); the screen shows them before the schedule is saved."""
    out: List[datetime] = []
    it = _iterator(cron, tz, after)
    for _ in range(count):
        try:
            out.append(next(it).astimezone(timezone.utc))
        except StopIteration:
            break
    return out


def explain(cron: str, tz: Optional[str] = None) -> str:
    """The schedule in words, for the approval prompt and the screen: 'At 09:00 on Monday through Friday (Europe/London)'."""
    try:
        text = _iterator(cron, tz or "UTC", datetime.now(timezone.utc)).explain()
    except ScheduleError:
        text = cron
    return f"{text} ({tz})" if tz else text


def check(cron: str, tz: Optional[str], *, min_gap_seconds: int, now: Optional[datetime] = None) -> Tuple[str, str]:
    """
    Validate a schedule for saving; returns (normalised line, time zone). Raises ScheduleError with a readable reason:
    not 5 fields, a bad field, an unknown zone, a line that never runs, or one that runs more often than ``min_gap_seconds``.
    """
    line = normalise_line(cron)
    zone = tz or "UTC"
    _zone(zone)
    now = now or datetime.now(timezone.utc)
    times = next_times(line, zone, now, _SAMPLES)
    if not times:
        raise ScheduleError("This schedule never runs: no date matches that line.")
    if len(times) > 1:
        shortest = min((b - a).total_seconds() for a, b in zip(times, times[1:]))
        if shortest < min_gap_seconds:
            raise ScheduleError(
                f"This schedule runs as often as every {_human(shortest)}; the least allowed is {_human(min_gap_seconds)}. "
                "Use 'every N seconds' for something more frequent.")
    return line, zone


def _human(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds % 3600 == 0 and seconds >= 3600:
        n = seconds // 3600
        return f"{n} hour{'s' if n != 1 else ''}"
    if seconds % 60 == 0 and seconds >= 60:
        n = seconds // 60
        return f"{n} minute{'s' if n != 1 else ''}"
    return f"{seconds} second{'s' if seconds != 1 else ''}"


def start_delay_seconds(daemon_id: Optional[str]) -> int:
    """A fixed delay for this daemon (the same every time), 0 to DAEMON_SCHEDULE_JITTER_SECONDS."""
    top = max(int(_settings.DAEMON_SCHEDULE_JITTER_SECONDS), 0)
    if not top or not daemon_id:
        return 0
    return int(hashlib.sha256(str(daemon_id).encode("utf-8")).hexdigest()[:8], 16) % (top + 1)


def has_schedule(row: Any) -> bool:
    return bool(getattr(row, "schedule_cron", None))


def is_automatic(row: Any) -> bool:
    """True when the scheduler is to start this daemon by itself (an interval or a clock schedule)."""
    return bool(getattr(row, "run_interval_seconds", None)) or has_schedule(row)


def next_run_for(row: Any, now: Optional[datetime] = None) -> Optional[datetime]:
    """
    When the scheduler should next start this daemon, counted from ``now``: the next clock time (plus the daemon's fixed start
    delay) for a schedule, ``now`` plus the interval for an interval, None for a manual-only daemon.
    """
    now = _aware(now or datetime.now(timezone.utc))
    if has_schedule(row):
        due = next_after(row.schedule_cron, getattr(row, "schedule_timezone", None) or "UTC", now)
        return due + timedelta(seconds=start_delay_seconds(getattr(row, "id", None))) if due else None
    interval = getattr(row, "run_interval_seconds", None)
    return now + timedelta(seconds=interval) if interval else None


def catch_up_decision(row: Any, now: Optional[datetime] = None) -> CatchUp:
    """
    What to do with a clock-scheduled daemon the scheduler found due. A run that starts within DAEMON_CATCH_UP_AFTER_SECONDS of
    its time is on time. A later one means EVA was closed (or asleep) at the time: run once for the most recent missed time if it
    is at most DAEMON_CATCH_UP_WINDOW_DAYS old (marked with how late), else drop it. A retry (lifecycle 'retrying') and an
    interval daemon are never catch-ups.
    """
    now = _aware(now or datetime.now(timezone.utc))
    due_at = getattr(row, "next_run_at", None)
    if not has_schedule(row) or due_at is None or getattr(row, "lifecycle_status", None) == "retrying":
        return CatchUp("on_time")
    if (now - _aware(due_at)).total_seconds() <= _settings.DAEMON_CATCH_UP_AFTER_SECONDS:
        return CatchUp("on_time")
    missed = previous_before(row.schedule_cron, getattr(row, "schedule_timezone", None) or "UTC", now)
    if missed is None or missed < now - timedelta(days=_settings.DAEMON_CATCH_UP_WINDOW_DAYS):
        return CatchUp("too_old", missed_at=missed)
    late = int((now - missed).total_seconds())
    if late <= _settings.DAEMON_CATCH_UP_AFTER_SECONDS:      # the most recent time was met; the older due time was a restart gap
        return CatchUp("on_time")
    return CatchUp("catch_up", late_seconds=late, missed_at=missed)


def add_skip(existing: Optional[list], reason: str, slot: Optional[datetime], now: Optional[datetime] = None) -> Optional[list]:
    """
    The list of recent skips with this one added, or None when the same slot already has this reason (a run that goes on for
    many minutes would otherwise be noted at every poll). Newest last, at most MAX_SKIPS_KEPT.
    """
    now = _aware(now or datetime.now(timezone.utc))
    slot_text = _aware(slot).isoformat() if slot else None
    entries = list(existing or [])
    if any(e.get("slot") == slot_text and e.get("reason") == reason for e in entries):
        return None
    entries.append({"at": now.isoformat(), "slot": slot_text, "reason": reason})
    return entries[-MAX_SKIPS_KEPT:]
