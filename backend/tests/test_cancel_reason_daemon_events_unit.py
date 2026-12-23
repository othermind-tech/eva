"""
Two things the frontend found (2026-12-06):

  1. a plan or tool approval nobody answered in time read "Cancelled by user." in the chat: the stream always said "user" and the
     runners overwrote the stored reason
  2. nothing was published when a waiting daemon run started, so daemon screens asked every 5 seconds
"""
from __future__ import annotations

import asyncio
import functools
import json
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from core.broker import local_broker
from core.execution.gate_wait import cancel_reason_of, cancelled_payload
from core.execution.models import ConversationExecution, ExecutionStatus
from core.execution.redis_registry import redis_execution_registry as registry
from core.types import TextChunk
from tests.test_daemon_approval_unit import _Gate, _execution, _uid
from tests.test_daemon_queue_unit import Queue


async def stored(execution_id, field):
    return await (await registry.connect()).hget(f"execution:{execution_id}", field)


class TestWhatTheStreamSays(unittest.IsolatedAsyncioTestCase):

    def test_what_the_user_did_is_user(self):
        for reason in ("user", "user_rejected_tool", "", None, "task_cancelled"):
            self.assertEqual(cancelled_payload(reason, "shell"), {"reason": "user"}, reason)

    def test_nobody_answering_is_named_with_a_sentence(self):
        self.assertEqual(cancelled_payload("approval_timeout", "plan"),
                         {"reason": "approval_timeout", "message": "Nobody approved the plan in time."})
        self.assertEqual(cancelled_payload("approval_timeout", "shell")["message"], "Nobody approved 'shell' in time.")
        self.assertEqual(cancelled_payload("approval_timeout", None)["message"], "Nobody approved the request in time.")

    def test_a_stand_in_run_is_the_user(self):
        self.assertEqual(cancel_reason_of(MagicMock()), "user")

    async def frame(self, fields):
        """The real stream endpoint on a run the broker reports as cancelled."""
        import api.eva_response as mod

        class Client:
            async def get(self, key):
                return "ex-1"

            async def hgetall(self, key):
                return {"user_id": "u-1", "status": "running", "created_at": "0", "execution_mode": "conversational"}

            async def hget(self, key, field):
                return {"status": "cancelled", **fields}.get(field)

        class Buffer:
            def chunks_from(self, start):
                return []

            def is_closed(self):
                return False

            async def wait_for_more(self, min_count, timeout=5.0):
                return None

        class Request:
            async def is_disconnected(self):
                return False

        with patch.object(mod, "_resolve_sse_auth", new=AsyncMock(return_value="u-1")), \
                patch.object(mod.redis_execution_registry, "connect", new=AsyncMock(return_value=Client())), \
                patch.object(local_broker, "get_shadow_buffer", return_value=Buffer()):
            response = await mod.eva_response_endpoint(request=Request(), conversation_id="c-1", sse_token=None)
            text = ""
            async for part in response.body_iterator:
                text += part
                if "event: done" in text:
                    break
        return json.loads(text.split("event: cancelled\ndata: ", 1)[1].split("\n\n", 1)[0])

    async def test_the_stream_says_the_time_ran_out(self):
        self.assertEqual(await self.frame({"cancel_reason": "approval_timeout", "cancel_detail": "plan"}),
                         {"reason": "approval_timeout", "message": "Nobody approved the plan in time."})

    async def test_the_stream_says_user_for_a_stop(self):
        self.assertEqual(await self.frame({"cancel_reason": "user"}), {"reason": "user"})


class TestRealRunsKeepTheReason(unittest.IsolatedAsyncioTestCase):

    def execution(self):
        return ConversationExecution(execution_id=str(uuid.uuid4()), conversation_id=f"c-{uuid.uuid4().hex[:8]}",
                                     user_id=f"u-{uuid.uuid4().hex[:8]}", session_id="s", status=ExecutionStatus.PENDING, buffer=None)

    def patched(self, module):
        from core.broker.shadow_buffer import LocalShadowBuffer
        self.published = []
        for p in (patch.object(local_broker, "get_shadow_buffer", return_value=LocalShadowBuffer()),
                  patch.object(module.event_bus, "publish", side_effect=self.published.append)):
            p.start()
            self.addCleanup(p.stop)

    def reasons_published(self):
        return [e.cancel_reason for e in self.published if type(e).__name__ == "ExecutionCancelled"]

    async def test_a_plan_nobody_answered(self):
        import core.execution.pev_runner as pev
        from config.settings import _USER_SESSIONS, set_user_session
        self.patched(pev)
        execution = self.execution()
        set_user_session(execution.user_id, provider="p", model="m", require_plan_approval=True)
        self.addCleanup(_USER_SESSIONS.pop, execution.user_id, None)
        plan = {"goal": "g", "success_criteria": [], "steps": [
            {"index": 0, "title": "t", "description": "d", "tool_hint": None, "status": "pending", "result_summary": None,
             "verified": False, "verification_notes": None}]}
        with patch.object(pev.planner_engine, "generate", new=AsyncMock(return_value=plan)), \
                patch.object(pev, "_gate_plan_approval", functools.partial(pev._gate_plan_approval, timeout_seconds=1)):
            await asyncio.wait_for(pev.run_pev_execution(execution=execution, agent=MagicMock(),
                                                         messages=[{"role": "user", "content": "x"}], finalizer=AsyncMock()), 20)
        self.assertEqual((await stored(execution.execution_id, "status"), await stored(execution.execution_id, "cancel_reason"),
                          await stored(execution.execution_id, "cancel_detail")), ("cancelled", "approval_timeout", "plan"))
        self.assertEqual(self.reasons_published(), ["approval_timeout"])

    async def test_a_chat_run_does_not_overwrite_the_reason(self):
        import core.execution.runner as runner
        from core.execution.gate_wait import note_approval_timeout
        self.patched(runner)
        execution = self.execution()

        class Agent:
            async def call(self, messages, stream=True):
                yield TextChunk(content="working")
                await note_approval_timeout(execution, "shell")
                execution.cancel_token.cancelled = True
                yield TextChunk(content="never")

        await runner.run_execution(execution=execution, agent=Agent(), messages=[{"role": "user", "content": "x"}], finalizer=AsyncMock())
        self.assertEqual((await stored(execution.execution_id, "cancel_reason"), await stored(execution.execution_id, "cancel_detail")),
                         ("approval_timeout", "shell"))
        self.assertEqual(self.reasons_published(), ["approval_timeout"])

    async def test_a_stop_is_still_the_user(self):
        import core.execution.runner as runner
        self.patched(runner)
        execution = self.execution()

        class Agent:
            async def call(self, messages, stream=True):
                yield TextChunk(content="working")
                execution.cancel_token.cancelled = True
                yield TextChunk(content="never")

        await runner.run_execution(execution=execution, agent=Agent(), messages=[{"role": "user", "content": "x"}], finalizer=AsyncMock())
        self.assertEqual(await stored(execution.execution_id, "cancel_reason"), "user")
        self.assertEqual(self.reasons_published(), ["user"])

    async def test_a_tool_approval_that_times_out_names_the_tool(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=1)
        self.assertFalse(await gate.task)
        self.assertEqual((await stored(ex.execution_id, "cancel_reason"), await stored(ex.execution_id, "cancel_detail")),
                         ("approval_timeout", "file_write"))

    async def test_a_refused_tool_notes_no_timeout(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex)
        await gate.answer(False)
        self.assertFalse(await gate.task)
        self.assertIsNone(await stored(ex.execution_id, "cancel_detail"))


class TestDaemonScreensAreTold(Queue):

    async def asyncSetUp(self):
        self.feed = []
        self.read_status = False                  # only where it is asked for: a read left open at a test's end locks the database

        async def publish(user_id, payload):
            status = None
            if self.read_status and payload.get("running") is False:
                status = (await self.daemon()).lifecycle_status          # what a screen reading at this moment would see
            self.feed.append((user_id, payload, status))

        await super().asyncSetUp()
        patcher = patch.object(local_broker, "publish_event", new=publish)
        patcher.start()
        self.addCleanup(patcher.stop)

    def told(self):
        return [(p["event"], p["running"], p["queued_runs"]) for u, p, _s in self.feed if u == self.user and "queued_runs" in p]

    async def test_a_start_a_wait_the_next_start_and_the_end(self):
        first = await self.trigger()
        second = await self.trigger(queue_if_running=True)
        await self.trigger(queue_if_running=True)                              # adds nothing: nothing new to say
        await self.runs(1)
        await self.end(0)
        await self.runs(2)
        await self.end(1)
        await self.until(lambda: len(self.told()) >= 4, "four announcements")
        self.assertEqual(self.told(), [("daemon.triggered", True, 0), ("daemon.updated", True, 1),
                                       ("daemon.triggered", True, 0), ("daemon.updated", False, 0)])
        events = [p for u, p, _s in self.feed if u == self.user]
        self.assertEqual([events[0]["execution_id"], events[2]["execution_id"]], [first.execution_id, second.execution_id])
        row = await self.daemon()
        self.assertEqual({(p["daemon_name"], p["conversation_id"]) for p in events}, {(self.name, row.id)})

    async def test_the_last_word_comes_after_the_daemon_is_marked_idle(self):
        self.read_status = True
        await self.trigger()
        await self.runs(1)
        await self.end(0)
        await self.until(lambda: any(not p["running"] for _u, p, _s in self.feed if "running" in p), "the idle announcement")
        await self.until(lambda: any(s for _u, _p, s in self.feed), "the status was read")
        [status] = [s for _u, p, s in self.feed if p.get("running") is False]
        self.assertEqual(status, "idle")                                       # a screen that reads now sees the truth

    async def test_a_webhook_that_only_joins_the_line_is_announced(self):
        from core.daemons.run_queue import WEBHOOK, run_queue
        await self.trigger()
        await run_queue.submit(await self.daemon(), WEBHOOK, override_trigger="w")
        self.assertEqual(self.told()[-1], ("daemon.updated", True, 1))

    async def test_a_dropped_line_is_announced(self):
        from core.daemons.run_queue import run_queue
        await self.trigger()
        await self.trigger(queue_if_running=True)
        run_queue.clear(await self.daemon())
        await self.until(lambda: self.told()[-1] == ("daemon.updated", True, 0), "the drop")
        count = len(self.told())
        run_queue.clear(await self.daemon())                                   # nothing to drop: nothing to say
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.told()), count)

    async def test_a_scheduled_start_is_announced_and_a_skipped_turn_is_not(self):
        from core.daemons.run_queue import SCHEDULE, run_queue
        await run_queue.submit(await self.daemon(), SCHEDULE)
        await run_queue.submit(await self.daemon(), SCHEDULE)
        self.assertEqual(self.told(), [("daemon.triggered", True, 0)])

    def sources(self):
        return [(p["event"], p.get("source")) for u, p, _s in self.feed if u == self.user and "queued_runs" in p]

    async def test_a_start_says_what_started_it_and_a_line_change_does_not(self):
        from core.daemons.run_queue import WEBHOOK, run_queue
        await self.trigger()                                                    # the API's manual start
        await run_queue.submit(await self.daemon(), WEBHOOK, override_trigger="w")
        await self.trigger(queue_if_running=True)
        await self.until(lambda: len(self.sources()) >= 3, "the start and two waits")
        self.assertEqual(self.sources(), [("daemon.triggered", "manual"), ("daemon.updated", None), ("daemon.updated", None)])
        await self.runs(1)
        await self.end(0)                                                       # the two in line start one after the other
        await self.runs(2)
        await self.end(1)
        await self.runs(3)
        await self.end(2)
        await self.until(lambda: [e for e, _ in self.sources()].count("daemon.triggered") == 3, "three starts")
        self.assertEqual(sorted(src for e, src in self.sources() if e == "daemon.triggered"), ["manual", "manual", "webhook"])
        self.assertTrue(all(src is None for e, src in self.sources() if e == "daemon.updated"))

    async def test_every_kind_of_start_is_named(self):
        from core.daemons.run_queue import AGENT, EVENT, SCHEDULE, run_queue
        for n, source in enumerate((SCHEDULE, EVENT, AGENT), start=1):
            await run_queue.submit(await self.daemon(), source)
            await self.runs(n)
            await self.end(n - 1)
        await self.until(lambda: [e for e, _ in self.sources()].count("daemon.triggered") == 3, "three starts")
        self.assertEqual([src for e, src in self.sources() if e == "daemon.triggered"], ["schedule", "event", "agent"])

    async def test_a_feed_that_fails_changes_nothing(self):
        with patch("core.events_publisher.publish_user_event", new=AsyncMock(side_effect=RuntimeError("feed down"))):
            await self.trigger()
            await self.trigger(queue_if_running=True)
            await self.runs(1)
            await self.end(0)
            await self.runs(2)


if __name__ == "__main__":
    unittest.main()
