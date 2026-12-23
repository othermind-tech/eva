"""
One run of a daemon at a time (2026-12-04).

Nothing stopped a second copy: a daemon stays "due" until its run is recorded, so the scheduler started another one at every poll
of a long run, and a manual, webhook, event or agent start never looked. Every start now goes through core/daemons/run_queue.py.
Here the daemons are real rows and every start path is the real one; only the run itself is replaced by one the test can hold.
"""
from __future__ import annotations

import asyncio
import hashlib
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from api import daemons as api
from core.daemons.registry import daemon_registry
from core.daemons.run_queue import AGENT, EVENT, MANUAL, SCHEDULE, WEBHOOK, run_queue
from core.daemons.scheduler import DaemonScheduler
from core.db.models import DaemonConfig, DaemonWebhook, Project, User
from core.db.session import AsyncSessionLocal


def _uid(prefix="q"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Held:
    """A daemon run the test holds open and ends when it likes."""

    def __init__(self):
        self.started = []                                  # (execution_id, override_trigger, daemon as given)
        self.gates = {}
        self.results = {}

    async def __call__(self, daemon, execution_id=None, override_trigger=None):
        self.started.append((execution_id, override_trigger, daemon))
        gate = self.gates.setdefault(execution_id, asyncio.Event())
        await gate.wait()
        result = self.results.get(execution_id, {"success": True})
        if isinstance(result, Exception):
            raise result
        return result


class Queue(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        run_queue._running.clear()
        run_queue._waiting.clear()
        self.held = Held()
        patcher = patch("core.daemons.runner.run_daemon", new=self.held)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user, self.name = _uid("u"), _uid("d")
        self.auth = {"user_id": self.user}
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@t.local", username=self.user, password_hash="x"))
            await db.commit()
        await daemon_registry.upsert(self.user, {"name": self.name, "run_interval_seconds": 3600})

    async def asyncTearDown(self):
        for _ in range(20):                                          # let every held run end, so no task outlives the test
            for gate in list(self.held.gates.values()):
                gate.set()
            run_queue._waiting.clear()
            await asyncio.sleep(0.05)
            if all(r.task is None or r.task.done() for r in run_queue._running.values()):
                break
        run_queue._running.clear()

    async def daemon(self):
        return await daemon_registry.get(self.user, self.name)

    async def until(self, condition, what):
        for _ in range(300):
            if await condition() if asyncio.iscoroutinefunction(condition) else condition():
                return
            await asyncio.sleep(0.01)
        self.fail(f"never happened: {what}")

    async def runs(self, count):
        await self.until(lambda: len(self.held.started) >= count, f"run {count} started")

    async def end(self, index=-1, result=None):
        """End a held run and wait until its outcome is recorded and the queue has moved on."""
        eid = self.held.started[index][0]
        if result is not None:
            self.held.results[eid] = result
        self.held.gates[eid].set()

        async def moved_on():
            row = await self.daemon()
            going = run_queue.running_id(row) if row is not None else None
            return going != eid
        await self.until(moved_on, "the run was recorded")
        await asyncio.sleep(0.05)

    async def trigger(self, **body):
        return await api.trigger_daemon(self.name, api.DaemonTriggerRequest(**body) if body else None, auth=self.auth)

    async def status(self):
        return await api.get_daemon_status(self.name, auth=self.auth)


# ---------------------------------------------------------------------------------------------------------------------
# 1. the schedule
# ---------------------------------------------------------------------------------------------------------------------

class TestSchedule(Queue):

    async def make_due(self):
        async with AsyncSessionLocal() as db:
            row = await db.get(DaemonConfig, (await self.daemon()).id)
            row.next_run_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            await db.commit()

    async def test_polls_during_a_long_run_start_no_second_copy(self):
        await self.make_due()
        scheduler = DaemonScheduler()
        for _ in range(3):
            await scheduler._poll()
            await asyncio.sleep(0.1)
        self.assertEqual(len([s for s in self.held.started if s[2].user_id == self.user]), 1)
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 0)          # skipped, not queued
        self.assertEqual((await self.status()).lifecycle_status, "running")        # a scheduled run shows as running too

    async def test_when_it_ends_the_next_time_is_set_and_it_can_run_again(self):
        await self.make_due()
        await DaemonScheduler()._poll()
        await self.runs(1)
        await self.end()
        row = await self.daemon()
        self.assertEqual(row.lifecycle_status, "idle")
        self.assertGreater(row.next_run_at.replace(tzinfo=timezone.utc), datetime.now(timezone.utc) + timedelta(minutes=30))
        await self.make_due()
        await DaemonScheduler()._poll()
        await self.runs(2)

    async def test_a_skipped_turn_ends_cleanly(self):
        await self.trigger()
        await asyncio.wait_for(DaemonScheduler()._fire(await self.daemon()), 5)           # no error, nothing to wait for
        await self.runs(1)
        self.assertEqual(len(self.held.started), 1)

    async def test_a_turn_that_falls_during_a_manual_run_is_skipped(self):
        await self.trigger()
        self.assertEqual((await run_queue.submit(await self.daemon(), SCHEDULE)).state, "busy")
        await self.runs(1)
        self.assertEqual(len(self.held.started), 1)


# ---------------------------------------------------------------------------------------------------------------------
# 2. a manual trigger
# ---------------------------------------------------------------------------------------------------------------------

class TestManual(Queue):

    async def test_when_idle_it_starts_at_once(self):
        out = await self.trigger()
        await self.runs(1)
        self.assertEqual((out.triggered, out.queued, out.execution_id), (True, False, self.held.started[0][0]))

    async def test_while_running_it_is_refused_unless_queueing_is_asked_for(self):
        first = await self.trigger()
        with self.assertRaises(HTTPException) as ctx:
            await self.trigger()
        self.assertEqual(ctx.exception.status_code, 409)
        detail = ctx.exception.detail
        self.assertEqual((detail["code"], detail["execution_id"], detail["queued"]),
                         ("daemon_already_running", first.execution_id, False))
        self.assertIn("already running", detail["message"])
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 0)

    async def test_one_waits_and_asking_again_adds_nothing_but_the_new_context(self):
        await self.trigger()
        one = await self.trigger(queue_if_running=True, context_message="first words")
        self.assertEqual((one.queued, one.context_used), (True, True))
        two = await self.trigger(queue_if_running=True, context_message="better words")
        three = await self.trigger(queue_if_running=True)                          # no context: the waiting one keeps it
        self.assertEqual({two.execution_id, three.execution_id}, {one.execution_id})
        self.assertEqual((await self.status()).queued_runs, 1)
        with self.assertRaises(HTTPException) as ctx:
            await self.trigger()
        self.assertTrue(ctx.exception.detail["queued"])
        await self.runs(1)
        self.assertEqual(len(self.held.started), 1)                                # nothing runs beside the first
        await self.end(0)
        await self.runs(2)
        eid, override, _daemon = self.held.started[1]
        self.assertEqual(eid, one.execution_id)                                    # the id given out is the one that runs
        self.assertIn("better words", override)
        self.assertNotIn("first words", override)
        row = await self.daemon()
        self.assertEqual((row.lifecycle_status, row.current_execution_id), ("running", one.execution_id))
        await self.end(1)
        self.assertEqual((await self.daemon()).lifecycle_status, "idle")
        self.assertIsNone(run_queue.running_id(await self.daemon()))

    async def test_queueing_when_nothing_runs_just_starts(self):
        out = await self.trigger(queue_if_running=True)
        self.assertFalse(out.queued)
        await self.runs(1)

    async def test_the_waiting_run_uses_the_daemon_as_it_is_when_it_starts(self):
        await self.trigger()
        await self.trigger(queue_if_running=True)
        await daemon_registry.upsert(self.user, {"name": self.name, "trigger_message": "the new task"})
        await self.runs(1)
        await self.end(0)
        await self.runs(2)
        self.assertEqual(self.held.started[1][2].trigger_message, "the new task")

    async def test_the_daemon_list_shows_what_waits(self):
        await self.trigger()
        await self.trigger(queue_if_running=True)
        self.assertEqual((await api.get_daemon(self.name, auth=self.auth)).queued_runs, 1)


# ---------------------------------------------------------------------------------------------------------------------
# 3. webhooks, events, and the agent tool
# ---------------------------------------------------------------------------------------------------------------------

class TestWebhooks(Queue):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.token = uuid.uuid4().hex
        async with AsyncSessionLocal() as db:
            db.add(DaemonWebhook(daemon_id=(await self.daemon()).id, user_id=self.user, daemon_name=self.name,
                                 secret_token=hashlib.sha256(self.token.encode()).hexdigest()))
            await db.commit()

    async def hook(self, payload):
        from api import webhooks
        request = MagicMock()
        request.body = AsyncMock(return_value=payload.encode())
        return await webhooks.webhook_trigger(self.token, request)

    async def test_each_call_waits_with_what_it_sent_and_runs_in_order(self):
        outs = [await self.hook(f"payload-{n}") for n in range(3)]
        self.assertEqual([o.queued for o in outs], [False, True, True])
        self.assertEqual(len({o.execution_id for o in outs}), 3)
        for n in range(3):
            await self.runs(n + 1)
            self.assertEqual(len(self.held.started), n + 1)
            eid, override, _d = self.held.started[n]
            self.assertEqual(eid, outs[n].execution_id)
            self.assertIn(f"payload-{n}", override)
            await self.end(n)

    async def test_a_full_line_refuses_and_a_manual_run_does_not_take_a_place(self):
        with patch("config.settings.DAEMON_QUEUE_MAX_EVENT_RUNS", 2):
            await self.hook("runs now")
            await self.trigger(queue_if_running=True)
            await self.hook("waits 1")
            await self.hook("waits 2")
            with self.assertRaises(HTTPException) as ctx:
                await self.hook("too many")
            self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (429, "daemon_queue_full"))
            self.assertEqual(ctx.exception.headers["Retry-After"], "60")
            self.assertEqual((await run_queue.submit(await self.daemon(), EVENT)).state, "full")        # one line for both
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 3)


class TestAgentTool(Queue):

    async def tool(self, **args):
        from tools.default.daemon_tools import TriggerDaemonTool
        instance = TriggerDaemonTool()
        instance.execution = SimpleNamespace(user_id=self.user, caller_agent_name="helper")
        return (await instance.run({"daemon_name": self.name, **args})).result

    async def test_in_the_background_it_waits_its_turn(self):
        first = await self.tool(message="one")
        second = await self.tool(message="two")
        self.assertEqual((first["triggered"], first.get("queued"), second["triggered"], second["queued"]), (True, None, True, True))
        self.assertNotIn("watch_execution_id", second["note"])                     # it has not started: nothing to watch yet
        await self.runs(1)
        await self.end(0)
        await self.runs(2)
        self.assertIn("two", self.held.started[1][1])

    async def test_asking_to_wait_while_it_runs_says_it_is_busy_and_queues_nothing(self):
        await self.trigger()
        out = await self.tool(wait=True)
        self.assertFalse(out["triggered"])
        self.assertIn("already running", out["error"])
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 0)

    async def test_waiting_gets_the_result(self):
        async def finish_soon():
            await self.runs(1)
            self.held.results[self.held.started[0][0]] = {"success": True, "output": "the answer"}
            self.held.gates[self.held.started[0][0]].set()
        helper = asyncio.create_task(finish_soon())
        out = await self.tool(wait=True, timeout_seconds=30)
        await helper
        self.assertEqual((out["success"], out["output"]), (True, "the answer"))

    async def test_giving_up_waiting_leaves_the_run_going(self):
        real = asyncio.wait_for

        async def impatient(awaitable, timeout):
            return await real(awaitable, 0.1 if timeout == 5.0 else timeout)

        with patch("tools.default.daemon_tools.asyncio.wait_for", new=impatient):
            out = await self.tool(wait=True, timeout_seconds=5)
        self.assertIn("still running", out["error"])
        row = await self.daemon()
        self.assertEqual(run_queue.running_id(row), out["execution_id"])           # it used to be cancelled here
        self.assertEqual((row.failure_count, row.lifecycle_status), (0, "running"))
        await self.end(0)
        self.assertEqual((await self.daemon()).lifecycle_status, "idle")


# ---------------------------------------------------------------------------------------------------------------------
# 4. what drops the line, and what does not
# ---------------------------------------------------------------------------------------------------------------------

class TestDroppingTheLine(Queue):

    async def two_waiting(self):
        await self.trigger()
        await self.trigger(queue_if_running=True)
        await run_queue.submit(await self.daemon(), WEBHOOK, override_trigger="w")
        await self.runs(1)
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 2)

    async def test_a_run_the_user_stopped_takes_the_line_with_it(self):
        for reason in ("cancelled", "user", ""):
            with self.subTest(reason=reason):
                self.held.started.clear()
                await self.two_waiting()
                await self.end(0, {"success": False, "cancelled": True, "cancel_reason": reason})
                self.assertEqual(len(self.held.started), 1)
                self.assertEqual(run_queue.waiting_count(await self.daemon()), 0)
                self.assertIsNone(run_queue.running_id(await self.daemon()))

    async def test_a_refused_or_unanswered_approval_or_a_stuck_run_does_not(self):
        for reason in ("approval_timeout", "user_rejected_tool", "watchdog_timeout_running"):
            with self.subTest(reason=reason):
                self.held.started.clear()
                run_queue._running.clear()
                run_queue._waiting.clear()
                await self.two_waiting()
                await self.end(0, {"success": False, "cancelled": True, "cancel_reason": reason})
                await self.runs(2)
                self.assertEqual(run_queue.waiting_count(await self.daemon()), 1)

    async def test_a_failed_or_crashed_run_is_recorded_and_the_next_one_starts(self):
        for outcome in ({"success": False, "error": "boom"}, RuntimeError("crash")):
            with self.subTest(outcome=str(outcome)):
                self.held.started.clear()
                run_queue._running.clear()
                run_queue._waiting.clear()
                before = (await self.daemon()).failure_count
                await self.two_waiting()
                await self.end(0, outcome)
                await self.runs(2)
                self.assertEqual((await self.daemon()).failure_count, before + 1)

    async def test_stop_on_the_daemon_screen_drops_the_line_and_says_how_many(self):
        await self.two_waiting()
        out = await api.cancel_daemon_execution(self.name, auth=self.auth)
        self.assertEqual(out["queued_dropped"], 2)
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 0)

    async def test_pausing_disabling_or_deleting_drops_the_line(self):
        async def paused():
            await api.pause_daemon(self.name, auth=self.auth)

        async def disabled():
            await daemon_registry.upsert(self.user, {"name": self.name, "enabled": False})

        async def deleted():
            await daemon_registry.delete(self.user, self.name)

        for action in (paused, disabled, deleted):
            with self.subTest(action=action.__name__):
                run_queue._running.clear()
                run_queue._waiting.clear()
                self.held.started.clear()
                await daemon_registry.upsert(self.user, {"name": self.name, "enabled": True})
                await self.two_waiting()
                row = await self.daemon()
                await action()
                self.assertEqual(run_queue.waiting_count(row), 0)

    async def test_pausing_the_project_drops_the_line(self):
        pid = str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            db.add(Project(id=pid, user_id=self.user, name="p"))
            row = await db.get(DaemonConfig, (await self.daemon()).id)
            row.project_id = pid
            await db.commit()
        await self.two_waiting()
        await daemon_registry.pause_for_project(self.user, pid)
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 0)

    async def test_a_daemon_found_disabled_when_its_turn_comes_does_not_run(self):
        await self.two_waiting()
        async with AsyncSessionLocal() as db:                                       # behind the registry's back
            row = await db.get(DaemonConfig, (await self.daemon()).id)
            row.enabled = False
            await db.commit()
        await self.end(0)
        self.assertEqual(len(self.held.started), 1)
        self.assertEqual(run_queue.waiting_count(await self.daemon()), 0)
        self.assertIsNone(run_queue.running_id(await self.daemon()))

    async def test_another_daemon_under_the_same_name_does_not_inherit_the_line(self):
        await self.two_waiting()
        old = await self.daemon()
        async with AsyncSessionLocal() as db:
            await db.delete(await db.get(DaemonConfig, old.id))
            await db.flush()
            db.add(DaemonConfig(id=str(uuid.uuid4()), user_id=self.user, name=self.name))
            await db.commit()
        self.held.gates[self.held.started[0][0]].set()
        await self.until(lambda: run_queue.running_id(old) is None, "the old run ended")
        self.assertEqual((len(self.held.started), run_queue.waiting_count(old)), (1, 0))


# ---------------------------------------------------------------------------------------------------------------------
# 5. never stuck
# ---------------------------------------------------------------------------------------------------------------------

class TestNeverStuck(Queue):

    async def test_two_starts_at_the_same_moment_give_one_run(self):
        daemon = await self.daemon()
        outs = await asyncio.gather(run_queue.submit(daemon, MANUAL), run_queue.submit(daemon, WEBHOOK, override_trigger="w"),
                                    run_queue.submit(daemon, SCHEDULE), run_queue.submit(daemon, AGENT, queue=False))
        self.assertEqual([o.state for o in outs], ["started", "queued", "busy", "busy"])
        await self.runs(1)
        self.assertEqual(len(self.held.started), 1)

    async def test_two_daemons_do_not_block_each_other(self):
        other = _uid("d")
        await daemon_registry.upsert(self.user, {"name": other})
        await self.trigger()
        await api.trigger_daemon(other, auth=self.auth)
        await self.runs(2)

    async def test_a_run_whose_task_ended_without_a_word_blocks_nothing(self):
        await self.trigger()
        await self.runs(1)
        run = run_queue._running[f"{self.user}:{(await self.daemon()).id}"]
        run.task.cancel()
        await asyncio.sleep(0.05)
        self.assertIsNone(run_queue.running_id(await self.daemon()))
        self.assertFalse((await self.trigger()).queued)

    async def test_a_run_that_died_before_it_began_blocks_nothing(self):
        submitted = await run_queue.submit(await self.daemon(), MANUAL)
        submitted.task.cancel()                                 # before its first line ran: nothing could tidy up after it
        await asyncio.sleep(0.05)
        self.assertEqual(self.held.started, [])
        self.assertIsNone(run_queue.running_id(await self.daemon()))
        self.assertFalse((await self.trigger()).queued)

    async def test_nothing_is_kept_about_a_daemon_once_its_runs_are_over(self):
        await self.trigger()
        await self.trigger(queue_if_running=True)
        await self.runs(1)
        await self.end(0)
        await self.runs(2)
        await self.end(1)
        key = f"{self.user}:{(await self.daemon()).id}"
        await self.until(lambda: key not in run_queue._running, "the slot was freed")
        self.assertNotIn(key, run_queue._waiting)

    async def test_a_start_that_cannot_be_written_down_still_runs(self):
        with patch.object(daemon_registry, "set_lifecycle_status", new=AsyncMock(side_effect=RuntimeError("db"))):
            await self.trigger()
        await self.runs(1)

    async def test_an_outcome_that_cannot_be_recorded_does_not_stop_the_line(self):
        await self.trigger()
        await self.trigger(queue_if_running=True)
        await self.runs(1)
        with patch.object(daemon_registry, "record_outcome", new=AsyncMock(side_effect=RuntimeError("db"))):
            self.held.gates[self.held.started[0][0]].set()
            await self.runs(2)

    async def test_a_line_that_cannot_be_read_is_dropped_and_the_daemon_is_free(self):
        await self.trigger()
        await self.trigger(queue_if_running=True)
        await self.runs(1)
        daemon = await self.daemon()
        with patch.object(daemon_registry, "get", new=AsyncMock(side_effect=RuntimeError("db"))):
            self.held.gates[self.held.started[0][0]].set()
            await self.until(lambda: run_queue.running_id(daemon) is None, "freed")
        self.assertEqual(run_queue.waiting_count(daemon), 0)


# ---------------------------------------------------------------------------------------------------------------------
# 6. "Sync now"
# ---------------------------------------------------------------------------------------------------------------------

class TestProjectSync(Queue):

    async def test_a_second_sync_is_not_started_or_queued(self):
        from api import projects
        pid = str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            db.add(Project(id=pid, user_id=self.user, name=_uid("p")))
            await db.commit()
        first = await projects.sync_project(pid, auth=self.auth)
        self.assertTrue(first["triggered"])
        with self.assertRaises(HTTPException) as ctx:
            await projects.sync_project(pid, auth=self.auth)
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (409, "sync_already_running"))
        self.assertEqual(ctx.exception.detail["execution_id"], first["execution_id"])
        await self.runs(1)
        daemon = self.held.started[0][2]
        self.assertEqual((len(self.held.started), run_queue.waiting_count(daemon)), (1, 0))


if __name__ == "__main__":
    unittest.main()
