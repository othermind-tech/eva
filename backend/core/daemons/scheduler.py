# core/daemons/scheduler.py
#
# G-008: Daemon Scheduler
#
# A lightweight async background loop that:
#   1. Wakes up every POLL_INTERVAL_SECONDS (default 60)
#   2. Queries all enabled daemons whose next_run_at <= now
#   3. Fires each due daemon as a background asyncio task
#   4. Updates last_run_at / next_run_at in the DB after each run
#
# One run of a daemon at a time (core/daemons/run_queue.py): a daemon stays "due" until its run is recorded, so every poll
# during a long run used to start another copy.
#
# The scheduler is started inside the FastAPI lifespan context manager
# (main.py) as a background asyncio task.  It is cancelled cleanly on
# shutdown.
#
# Design notes:
#   - Each daemon run is an independent asyncio task — slow daemons don't
#     block the poll loop or each other.
#   - run_daemon() obtains the LocalBroker adapter internally for the
#     blackboard and inter-agent messaging.
#   - If a daemon raises an unhandled exception, the error is logged and
#     the daemon is rescheduled normally (it doesn't permanently disable it).

from __future__ import annotations

import asyncio
import logging
from typing import Any

from config.settings import DAEMON_SCHEDULER_POLL_SECONDS

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = DAEMON_SCHEDULER_POLL_SECONDS


class DaemonScheduler:
    """
    Background scheduler that fires daemon agents on their configured intervals.

    Usage (in main.py lifespan):
        scheduler = DaemonScheduler()
        task = asyncio.create_task(scheduler.run())
        yield
        task.cancel()
    """

    def __init__(self) -> None:
        pass

    async def run(self) -> None:
        """Main scheduler loop — runs until cancelled."""
        logger.info("[DaemonScheduler] Started (poll interval: %ds)", POLL_INTERVAL_SECONDS)

        while True:
            try:
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
                await self._poll()
            except asyncio.CancelledError:
                logger.info("[DaemonScheduler] Shutting down.")
                break
            except Exception as exc:
                # Never let the poll loop crash permanently
                logger.error("[DaemonScheduler] Poll error (continuing): %s", exc)

    async def _poll(self) -> None:
        """Find and fire all daemons that are due to run."""
        from core.daemons.registry import daemon_registry

        try:
            due = await daemon_registry.list_due()
        except Exception as exc:
            logger.error("[DaemonScheduler] list_due failed: %s", exc)
            return

        if not due:
            return

        logger.info("[DaemonScheduler] %d daemon(s) due to run", len(due))

        for daemon in due:
            asyncio.create_task(
                self._fire(daemon),
                name=f"daemon-{daemon.name}-{daemon.user_id[:8]}",
            )

    async def _fire(self, daemon: Any) -> None:
        """Start one scheduled run and wait for it. While a run of this daemon is going, the turn is skipped."""
        from core.daemons import schedule
        from core.daemons.registry import daemon_registry
        from core.daemons.run_queue import SCHEDULE, STARTED, run_queue

        # A clock schedule whose time passed while EVA was closed: run once, late, for the most recent missed time, or drop it
        # when that is older than the catch-up window. Either way the turn is recorded.
        decision = schedule.catch_up_decision(daemon)
        if decision.kind == "too_old":
            logger.info("[DaemonScheduler] %s: the missed time %s is older than the catch-up window; skipped", daemon.name, decision.missed_at)
            await daemon_registry.drop_missed_turn(daemon.user_id, daemon.name, decision.missed_at)
            return

        late = decision.late_seconds if decision.kind == "catch_up" else None
        submitted = await run_queue.submit(daemon, SCHEDULE, late_seconds=late)
        if submitted.state != STARTED:
            logger.debug("[DaemonScheduler] %s is still running; this turn is skipped", daemon.name)
            # Not a skip when the run that is going was started for this very time (two looks at the same overdue time, the second
            # before the first start had moved the next run on): only a time that comes while a run goes is skipped.
            same_slot = run_queue.started_for_slot(daemon)
            if schedule.has_schedule(daemon) and not (same_slot is not None and same_slot == daemon.next_run_at):
                await daemon_registry.note_skip(daemon.user_id, daemon.name, schedule.SKIP_PREVIOUS_RUN_GOING, daemon.next_run_at)
            return
        logger.info("[DaemonScheduler] Firing daemon: %s (user=%s)%s", daemon.name, daemon.user_id,
                    f" as a catch-up, {late}s late" if late is not None else "")
        await submitted.task
