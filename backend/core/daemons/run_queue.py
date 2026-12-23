# core/daemons/run_queue.py
"""
One run of a daemon at a time, with a short line of waiting runs (2026-12-04).

Nothing stopped a second copy: the scheduler started a daemon again at every poll while its run was still going (it stays "due" until
the run is recorded), and a manual, webhook or event start never looked. Two copies work on the same files, repeat the same actions
and cost twice. Every start now goes through ``run_queue.submit``:

  source      while the daemon is running
  ----------  -------------------------------------------------------------------------------------------------
  schedule    skipped (the next time is set when the run that is going ends)
  manual      waits: one at most; asking again updates its extra context and adds nothing
  webhook     waits, each with what it sent, up to DAEMON_QUEUE_MAX_EVENT_RUNS (together with events)
  event       the same as a webhook
  agent       the trigger_daemon tool: waits like a webhook; with wait=true it is told the daemon is busy

A waiting run starts when the one before it ends, with the daemon's configuration as it is then. The line is dropped when the user
stops the run, or when the daemon is paused, disabled or deleted. A run that ended because an approval was refused or not answered
is not the user stopping the daemon, so the line moves on.

Screens are told on the user's event feed instead of asking: ``daemon.triggered`` when any run starts, ``daemon.updated`` when the
line changes and once a finished run has been recorded with nothing next. Both carry ``running`` and ``queued_runs``. (The runner's own
``daemon.completed`` / ``failed`` / ``cancelled`` go out before the outcome is recorded.)

The line lives in memory: it is lost when EVA closes. "Running" is judged by the task being alive, so a crash cannot leave a daemon
blocked.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import config.settings as _settings

logger = logging.getLogger(__name__)

SCHEDULE, MANUAL, WEBHOOK, EVENT, AGENT = "schedule", "manual", "webhook", "event", "agent"
STARTED, QUEUED, ALREADY_QUEUED, BUSY, FULL = "started", "queued", "already_queued", "busy", "full"

# Why a cancelled run was cancelled, when it was not the user stopping the daemon.
_NOT_A_STOP = ("approval_timeout", "user_rejected_tool")


@dataclass
class _Run:
    execution_id: str
    task: Optional["asyncio.Task"] = None           # None only while the start is being written down
    slot: Any = None                                # a scheduled start: the time it was started for (the daemon's next_run_at then)


@dataclass
class _Waiting:
    execution_id: str
    source: str
    override_trigger: Optional[str]
    queued_at: float


@dataclass
class Submitted:
    state: str                                      # started | queued | already_queued | busy | full
    execution_id: Optional[str] = None
    task: Optional["asyncio.Task"] = None           # set when this call started a run


def _key(daemon: Any) -> str:
    return f"{daemon.user_id}:{getattr(daemon, 'id', None) or daemon.name}"


class DaemonRunQueue:

    def __init__(self) -> None:
        self._running: Dict[str, _Run] = {}
        self._waiting: Dict[str, List[_Waiting]] = {}
        self._announcing: set = set()                  # announcements under way (a task nothing refers to may be collected)

    # -- telling the screens ------------------------------------------------------------------------------------------
    async def _announce(self, daemon: Any, event: str, summary: str, execution_id: str = "", source: Optional[str] = None,
                        late_seconds: Optional[int] = None) -> None:
        try:
            from core.events_publisher import publish_user_event  # noqa: PLC0415
            await publish_user_event(
                user_id=daemon.user_id, event=event, execution_id=execution_id, summary=summary, daemon_name=daemon.name,
                extra={"conversation_id": getattr(daemon, "id", None), "running": self.running_id(daemon) is not None,
                       "queued_runs": self.waiting_count(daemon),
                       # what started the run (schedule | manual | webhook | event | agent): only on a start
                       **({"source": source} if source else {}),
                       # a clock-scheduled run for a time missed while EVA was closed: how late it starts (seconds)
                       **({"late_seconds": late_seconds} if late_seconds is not None else {})},
            )
        except Exception as exc:  # noqa: BLE001 -- a screen that is not told must not change what runs
            logger.debug("[DaemonQueue] could not announce %s: %s", event, exc)

    async def _line_changed(self, daemon: Any) -> None:
        await self._announce(daemon, "daemon.updated", f"Daemon '{daemon.name}': {self.waiting_count(daemon)} run(s) waiting.")

    # -- looking ------------------------------------------------------------------------------------------------------
    def running_id(self, daemon: Any) -> Optional[str]:
        """The execution id of the run that is going, or None."""
        run = self._running.get(_key(daemon))
        if run is None or (run.task is not None and run.task.done()):
            return None
        return run.execution_id

    def started_for_slot(self, daemon: Any) -> Any:
        """The time the run that is going was started for, when the scheduler started it (else None)."""
        run = self._running.get(_key(daemon))
        return None if run is None or (run.task is not None and run.task.done()) else run.slot

    def waiting_count(self, daemon: Any) -> int:
        return len(self._waiting.get(_key(daemon)) or [])

    def has_manual_waiting(self, daemon: Any) -> bool:
        return any(w.source == MANUAL for w in self._waiting.get(_key(daemon)) or [])

    def clear(self, daemon: Any) -> int:
        """Drop what is waiting (not the run that is going). Returns how many were dropped."""
        dropped = len(self._waiting.pop(_key(daemon), []))
        if dropped:
            logger.info("[DaemonQueue] dropped %d waiting run(s) of %s", dropped, getattr(daemon, "name", "?"))
            try:
                task = asyncio.get_running_loop().create_task(self._line_changed(daemon))
                self._announcing.add(task)
                task.add_done_callback(self._announcing.discard)
            except RuntimeError:                      # no loop: nobody to tell
                pass
        return dropped

    # -- starting -----------------------------------------------------------------------------------------------------
    async def submit(self, daemon: Any, source: str, *, override_trigger: Optional[str] = None, queue: bool = True,
                     late_seconds: Optional[int] = None) -> Submitted:
        """Start a run of ``daemon`` now, or do what the table above says for ``source`` while one is going."""
        key = _key(daemon)
        going = self.running_id(daemon)
        if going is None:
            run = await self._start(key, daemon, str(uuid.uuid4()), override_trigger, source, late_seconds)
            return Submitted(STARTED, run.execution_id, run.task)
        # No await from here on: the line cannot change under this call.
        if source == SCHEDULE or not queue:
            return Submitted(BUSY, going)
        line = self._waiting.setdefault(key, [])
        if source == MANUAL:
            existing = next((w for w in line if w.source == MANUAL), None)
            if existing is not None:
                if override_trigger:
                    existing.override_trigger = override_trigger
                return Submitted(ALREADY_QUEUED, existing.execution_id)
        elif sum(w.source != MANUAL for w in line) >= _settings.DAEMON_QUEUE_MAX_EVENT_RUNS:
            return Submitted(FULL)
        item = _Waiting(str(uuid.uuid4()), source, override_trigger, time.time())
        line.append(item)
        logger.info("[DaemonQueue] %s is running; a %s run waits (%d in line)", daemon.name, source, len(line))
        await self._line_changed(daemon)
        return Submitted(QUEUED, item.execution_id)

    async def _start(self, key: str, daemon: Any, execution_id: str, override_trigger: Optional[str], source: str,
                     late_seconds: Optional[int] = None) -> _Run:
        run = _Run(execution_id, slot=getattr(daemon, "next_run_at", None) if source == SCHEDULE else None)
        self._running[key] = run                    # taken before the first await: no second start can slip in
        try:
            try:
                from core.daemons.registry import daemon_registry  # noqa: PLC0415
                await daemon_registry.set_lifecycle_status(daemon.user_id, daemon.name, "running", execution_id=execution_id,
                                                           late_seconds=late_seconds, advance_next_run=(source == SCHEDULE))
            except Exception as exc:  # noqa: BLE001 -- the status is a display; the run still starts
                logger.warning("[DaemonQueue] could not mark %s running: %s", daemon.name, exc)
            run.task = asyncio.create_task(self._drive(key, daemon, execution_id, override_trigger),
                                           name=f"daemon-{daemon.name}-{str(daemon.user_id)[:8]}")
        except BaseException:
            self._running.pop(key, None)
            raise
        await self._announce(daemon, "daemon.triggered", f"Daemon '{daemon.name}' started.", execution_id, source, late_seconds)
        return run

    # -- running ------------------------------------------------------------------------------------------------------
    async def _drive(self, key: str, daemon: Any, execution_id: str, override_trigger: Optional[str]) -> dict:
        """One run, from start to recorded outcome, then whatever is next. Returns what run_daemon returned."""
        from core.daemons import runner  # noqa: PLC0415
        from core.daemons.registry import daemon_registry  # noqa: PLC0415
        try:
            try:
                result = await runner.run_daemon(daemon=daemon, execution_id=execution_id, override_trigger=override_trigger)
            except Exception as exc:  # noqa: BLE001
                logger.exception("[DaemonQueue] Unhandled exception in daemon run: %s", exc)
                result = {"success": False, "error": str(exc)}
            try:
                await daemon_registry.record_outcome(daemon.user_id, daemon.name, result)
            except Exception as exc:  # noqa: BLE001
                logger.error("[DaemonQueue] could not record the outcome: daemon=%s err=%s", daemon.name, exc)
            reason = str(result.get("cancel_reason") or "")
            if result.get("cancelled") and reason not in _NOT_A_STOP and not reason.startswith("watchdog"):
                self.clear(daemon)                  # the user stopped it, whichever Stop they used
            await self._start_next(key, daemon)
            return result
        except asyncio.CancelledError:
            self._running.pop(key, None)            # EVA is closing: nothing more starts
            raise

    async def _start_next(self, key: str, daemon: Any) -> None:
        from core.daemons.registry import daemon_registry  # noqa: PLC0415
        try:
            if self._waiting.get(key):
                fresh = await daemon_registry.get(daemon.user_id, daemon.name)      # as it is now, not as it was
                line = self._waiting.get(key)
                if line and fresh is not None and fresh.enabled and getattr(fresh, "id", None) == getattr(daemon, "id", None):
                    item = line.pop(0)
                    await self._start(key, fresh, item.execution_id, item.override_trigger, item.source)
                    return
                self.clear(daemon)                   # gone, disabled, or another daemon under the same name
        except Exception as exc:  # noqa: BLE001
            logger.error("[DaemonQueue] could not start the next run of %s: %s", daemon.name, exc)
            self.clear(daemon)
        self._running.pop(key, None)
        self._waiting.pop(key, None)                # an empty line that is left
        await self._announce(daemon, "daemon.updated", f"Daemon '{daemon.name}' is idle.")


run_queue = DaemonRunQueue()
