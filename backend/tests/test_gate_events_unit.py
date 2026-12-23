"""
Plan approval and the step limit are announced on the app-wide event feed, and Stop ends the wait (2026-12-04).

The frontend found that only tool approvals were announced, so it asked the running list every few seconds. While adding the two
announcements: neither pause noticed Stop. The app showed the run as stopped while the run kept waiting, for up to an hour.
"""
from __future__ import annotations

import asyncio
import time
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from config.settings import _USER_SESSIONS, set_user_session
from core.broker import local_broker
from core.execution.models import ConversationExecution, ExecutionStatus
from core.execution.redis_registry import redis_execution_registry as registry
from core.record import context as record_context
from core.record import view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter
from core.types import ErrorChunk, TextChunk, ToolCallChunk, ToolExecutionResult, ToolExecutionStatus

PLAN = {"goal": "the goal", "success_criteria": [], "steps": [
    {"index": 0, "title": "step", "description": "d", "tool_hint": None, "status": "pending", "result_summary": None,
     "verified": False, "verification_notes": None}]}


class Pause(unittest.IsolatedAsyncioTestCase):
    """A run that can stop at a pause, with what it published on the user's feed and what it put on the record."""

    async def asyncSetUp(self):
        self.user, self.conv = f"gp-{uuid.uuid4().hex[:8]}", f"conv-{uuid.uuid4().hex[:8]}"
        self.events = []

        async def publish(user_id, payload):
            if user_id == self.user:
                self.events.append(payload)

        patcher = patch.object(local_broker, "publish_event", new=publish)
        patcher.start()
        self.addCleanup(patcher.stop)
        poll = patch("config.settings.APPROVAL_CANCEL_POLL_SECONDS", 0.05)
        poll.start()
        self.addCleanup(poll.stop)
        self.writer = RecordWriter.for_conversation(self.user, self.conv)
        await self.writer.user_message("go")
        token = record_context.set_current(self.writer)
        self.addCleanup(record_context.reset, token)

    def execution(self, status=ExecutionStatus.RUNNING):
        return ConversationExecution(execution_id=str(uuid.uuid4()), conversation_id=self.conv, user_id=self.user, session_id="s",
                                     status=status, buffer=None)

    def named(self, name):
        return [e for e in self.events if e["event"] == name]

    async def until(self, name, task=None):
        for _ in range(400):
            if self.named(name):
                return self.named(name)[-1]
            if task is not None and task.done():
                task.result()
            await asyncio.sleep(0.02)
        self.fail(f"{name} was not published; got {[e['event'] for e in self.events]}")

    async def stop(self, execution):
        """What POST /cancel does that a waiting run can see: the broker's status."""
        await registry.mark_execution_cancelled(execution.execution_id, reason="user")

    def rows(self):
        ref = StreamRef.conversation(self.user, self.conv)
        return [r for r in view.all_messages(ref, with_notices=True) if r.type == "approval"]


# ---------------------------------------------------------------------------------------------------------------------
# 1. the step limit
# ---------------------------------------------------------------------------------------------------------------------

class TestStepLimit(Pause):

    def gate(self, execution, **kw):
        from core.execution.step_extension import gate_step_extension
        return asyncio.create_task(gate_step_extension(execution, steps_used=8, max_steps=8, extensions_used=1,
                                                       extensions_max=3, **kw))

    async def answered(self, continue_, decision, text):
        from core.execution.step_extension import resolve_step_extension
        execution = self.execution()
        before = int(time.time())
        task = self.gate(execution)
        asked = await self.until("execution.awaiting_step_extension", task)
        self.assertEqual((asked["execution_id"], asked["conversation_id"], asked["execution_mode"]),
                         (execution.execution_id, self.conv, "conversational"))
        self.assertEqual((asked["steps_used"], asked["max_steps"], asked["extensions_used"], asked["extensions_max"]), (8, 8, 1, 3))
        self.assertGreaterEqual(asked["expires_at"], before + 3500)
        self.assertTrue(asked["summary"])
        self.assertEqual(self.named("execution.step_extension_resolved"), [])
        # the token on the feed is the one that answers
        self.assertTrue(await resolve_step_extension(asked["step_extension_token"], continue_))
        self.assertEqual(await asyncio.wait_for(task, 5), continue_)
        done = await self.until("execution.step_extension_resolved")
        self.assertEqual((done["decision"], done["step_extension_token"], done["conversation_id"]),
                         (decision, asked["step_extension_token"], self.conv))
        self.assertFalse(execution.cancel_token.cancelled)
        self.assertEqual([r.content for r in self.rows()], [text])

    async def test_continued(self):
        await self.answered(True, "continued", "Allowed more steps")

    async def test_stopped_at_the_limit(self):
        await self.answered(False, "stopped", "Stopped at the step limit")

    async def test_not_answered_in_time(self):
        execution = self.execution()
        self.assertFalse(await asyncio.wait_for(self.gate(execution, timeout_seconds=1), 10))
        self.assertEqual((await self.until("execution.step_extension_resolved"))["decision"], "timed_out")
        self.assertFalse(execution.cancel_token.cancelled)
        self.assertEqual(execution.status, ExecutionStatus.AWAITING_STEP_EXTENSION)       # as before: the caller completes it

    async def test_stop_ends_the_wait_at_once(self):
        execution = self.execution()
        task = self.gate(execution)
        await self.until("execution.awaiting_step_extension", task)
        started = time.monotonic()
        await self.stop(execution)
        self.assertFalse(await asyncio.wait_for(task, 5))
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual((await self.until("execution.step_extension_resolved"))["decision"], "cancelled")
        self.assertTrue(execution.cancel_token.cancelled)
        self.assertEqual(execution.status, ExecutionStatus.RUNNING)                       # from where a cancel is a legal move
        [row] = self.rows()
        self.assertEqual((row.content, row.detail["decision"]), ("Stopped while asking about the step limit", "cancelled"))

    async def test_a_background_helper_is_named(self):
        execution = self.execution()
        execution.execution_mode, execution.caller_agent_name = "subagent_background", "researcher"
        task = self.gate(execution, timeout_seconds=1)
        asked = await self.until("execution.awaiting_step_extension", task)
        self.assertEqual(asked["daemon_name"], "researcher")
        await task

    async def test_a_feed_that_fails_does_not_change_the_outcome(self):
        from core.execution.step_extension import gate_step_extension
        with patch("core.events_publisher.publish_user_event", new=AsyncMock(side_effect=RuntimeError("feed down"))):
            self.assertFalse(await gate_step_extension(self.execution(), steps_used=1, max_steps=1, extensions_used=0,
                                                       extensions_max=1, timeout_seconds=1))


# ---------------------------------------------------------------------------------------------------------------------
# 2. plan approval
# ---------------------------------------------------------------------------------------------------------------------

class TestPlanApproval(Pause):

    def gate(self, execution, **kw):
        from core.execution.pev_runner import _gate_plan_approval
        return asyncio.create_task(_gate_plan_approval(execution, dict(PLAN), **kw))

    async def answered(self, answer, decision, gate_decision, text):
        from core.execution.pev_runner import resolve_plan_approval
        execution = self.execution(ExecutionStatus.PLANNING)
        task = self.gate(execution)
        asked = await self.until("execution.awaiting_plan_approval", task)
        self.assertEqual((asked["execution_id"], asked["conversation_id"]), (execution.execution_id, self.conv))
        self.assertGreater(asked["expires_at"], time.time() + 60)
        self.assertEqual(self.named("execution.plan_approval_resolved"), [])
        await resolve_plan_approval(asked["plan_approval_token"], answer, dict(PLAN) if answer == "edit" else None)
        result = await asyncio.wait_for(task, 5)
        self.assertEqual(result.decision, gate_decision)
        done = await self.until("execution.plan_approval_resolved")
        self.assertEqual((done["decision"], done["plan_approval_token"]), (decision, asked["plan_approval_token"]))
        self.assertEqual([r.content for r in self.rows()], [text])

    async def test_approved(self):
        await self.answered("approve", "approved", "approve", "Plan approved")

    async def test_edited(self):
        await self.answered("edit", "edited", "edit", "Plan edited and approved")

    async def test_rejected(self):
        await self.answered("reject", "rejected", "reject", "Plan rejected")

    async def test_not_answered_in_time(self):
        execution = self.execution(ExecutionStatus.PLANNING)
        result = await asyncio.wait_for(self.gate(execution, timeout_seconds=1), 10)
        self.assertEqual(result.decision, "reject")
        self.assertEqual((await self.until("execution.plan_approval_resolved"))["decision"], "timed_out")

    async def test_stop_ends_the_wait_at_once(self):
        execution = self.execution(ExecutionStatus.PLANNING)
        task = self.gate(execution)
        await self.until("execution.awaiting_plan_approval", task)
        await self.stop(execution)
        result = await asyncio.wait_for(task, 3)
        self.assertEqual((result.decision, result.reason), ("reject", None))
        self.assertEqual((await self.until("execution.plan_approval_resolved"))["decision"], "cancelled")
        [row] = self.rows()
        self.assertEqual((row.content, row.detail["decision"]), ("Stopped while the plan waited for approval", "cancelled"))


# ---------------------------------------------------------------------------------------------------------------------
# 3. the wait itself
# ---------------------------------------------------------------------------------------------------------------------

class TestTheWait(Pause):

    async def test_an_answer_that_is_there_is_returned(self):
        from core.execution.gate_wait import wait_for_decision
        client = await registry.connect()
        key = f"k-{uuid.uuid4().hex}"
        await client.rpush(key, "1")
        result, cancelled = await wait_for_decision(self.execution(), client, key, 30)
        self.assertEqual((result[1], cancelled), ("1", False))

    async def test_an_abort_ends_it_too_and_nothing_is_left_waiting(self):
        from core.execution.gate_wait import wait_for_decision
        client = await registry.connect()
        execution, key = self.execution(), f"k-{uuid.uuid4().hex}"
        waiting = asyncio.create_task(wait_for_decision(execution, client, key, 30))
        await asyncio.sleep(0.1)
        execution.cancel_token.cancelled = True
        self.assertEqual(await asyncio.wait_for(waiting, 3), (None, True))
        await asyncio.sleep(0.05)
        await client.rpush(key, "late")                                      # no abandoned wait swallows a later value
        await asyncio.sleep(0.2)                                             # one left behind would have taken it by now
        self.assertEqual((await client.blpop(key, timeout=1))[1], "late")

    async def test_a_cancelled_waiter_takes_its_pop_with_it(self):
        from core.execution.gate_wait import wait_for_decision
        client = await registry.connect()
        key = f"k-{uuid.uuid4().hex}"
        waiting = asyncio.create_task(wait_for_decision(self.execution(), client, key, 30))
        await asyncio.sleep(0.1)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        await asyncio.sleep(0.05)
        await client.rpush(key, "late")
        await asyncio.sleep(0.2)
        self.assertEqual((await client.blpop(key, timeout=1))[1], "late")


# ---------------------------------------------------------------------------------------------------------------------
# 4. real runs stopped while they wait
# ---------------------------------------------------------------------------------------------------------------------

class TestRealRunsStoppedWhileWaiting(Pause):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        set_user_session(self.user, provider="p", model="m", max_step_extensions=2, require_plan_approval=True)
        self.addCleanup(_USER_SESSIONS.pop, self.user, None)

    def patched(self, module):
        from core.broker.shadow_buffer import LocalShadowBuffer
        patches = [patch.object(local_broker, "get_shadow_buffer", return_value=LocalShadowBuffer()),
                   patch.object(module.event_bus, "publish")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def engine_at_its_step_limit(self, execution):
        from core.agent_engine import AgentEngine
        handler, dispatcher = MagicMock(), MagicMock()
        handler.tool_classes = {}
        dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
            status=ToolExecutionStatus.SUCCESS, output={"ok": True}, metadata=None))
        calls = {"n": 0}

        async def create_message(*args, **kwargs):
            calls["n"] += 1
            yield ToolCallChunk(tool_name="memory_recall", arguments={"query": f"q{calls['n']}"}, call_id=f"c{calls['n']}")

        handler.create_message = create_message
        with patch("core.agent_engine.create_provider_handler", return_value=handler):
            return AgentEngine(provider="p", api_key="k", model="m", reasoning=None, dispatcher=dispatcher,
                               execution=execution, max_steps=1)

    async def finalize(self, execution):
        from core.execution import worker_finalize as wf
        with patch.object(wf.title_generator, "generate_and_save", new=AsyncMock()), \
                patch.object(wf.memory_extractor, "extract_and_store", new=AsyncMock()), \
                patch.object(wf, "_flush_metrics", new=AsyncMock()), patch.object(wf, "HookRunner", new=MagicMock()):
            await wf._finalize_execution(
                execution_id=execution.execution_id, execution=execution, conversation_id=self.conv, user_id=self.user,
                execution_mode="conversational", session={}, resolved_project_id=None, project_status=None,
                captured_context={}, first_tool_step_msg_id=[self.writer.first_tool_round_id])

    async def test_a_chat_run_stopped_at_the_step_limit_is_cancelled(self):
        import core.execution.runner as runner
        self.patched(runner)
        execution = self.execution(ExecutionStatus.PENDING)
        finalizer = AsyncMock()
        await self.writer.model_call({"text": "", "tool_calls": [{"id": "c0", "name": "memory_recall", "arguments": {}}]})
        run = asyncio.create_task(runner.run_execution(execution=execution, agent=self.engine_at_its_step_limit(execution),
                                                       messages=[{"role": "user", "content": "go"}], finalizer=finalizer))
        await self.until("execution.awaiting_step_extension", run)
        started = time.monotonic()
        execution.cancel_token.cancelled = False
        await self.stop(execution)
        await asyncio.wait_for(run, 10)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(execution.status, ExecutionStatus.CANCELLED)
        self.assertEqual(finalizer.await_count, 1)
        self.assertEqual((await self.until("execution.step_extension_resolved"))["decision"], "cancelled")
        await self.finalize(execution)                                           # which cuts the run's tool rounds
        self.assertEqual([r.content for r in self.rows()], ["Stopped while asking about the step limit"])

    async def test_the_engine_says_nothing_more_after_a_stop_at_the_limit(self):
        execution = self.execution()

        async def stopped(ex, **_kw):
            ex.cancel_token.cancelled = True
            return False

        with patch("core.execution.step_extension.gate_step_extension", new=stopped):
            chunks = [c async for c in self.engine_at_its_step_limit(execution).call(
                messages=[{"role": "user", "content": "go"}], stream=True)]
        self.assertEqual([c for c in chunks if isinstance(c, ErrorChunk) and c.error_type == "tool-step_limit"], [])

    async def test_a_stream_that_ends_on_a_stop_with_nothing_after_it_is_cancelled(self):
        import core.execution.runner as runner
        self.patched(runner)
        execution = self.execution(ExecutionStatus.PENDING)

        class Agent:
            async def call(self, messages, stream=True):
                yield TextChunk(content="working")
                execution.cancel_token.cancelled = True                      # nothing more is yielded

        await runner.run_execution(execution=execution, agent=Agent(), messages=[{"role": "user", "content": "go"}],
                                   finalizer=AsyncMock())
        self.assertEqual(execution.status, ExecutionStatus.CANCELLED)

    async def test_a_plan_run_stopped_at_the_approval_is_cancelled(self):
        import core.execution.pev_runner as pev
        self.patched(pev)
        execution = self.execution(ExecutionStatus.PENDING)
        with patch.object(pev.planner_engine, "generate", new=AsyncMock(return_value=dict(PLAN))):
            run = asyncio.create_task(pev.run_pev_execution(execution=execution, agent=MagicMock(),
                                                            messages=[{"role": "user", "content": "go"}], finalizer=AsyncMock()))
            await self.until("execution.awaiting_plan_approval", run)
            await self.stop(execution)
            await asyncio.wait_for(run, 10)
        self.assertEqual(execution.status, ExecutionStatus.CANCELLED)
        self.assertEqual((await self.until("execution.plan_approval_resolved"))["decision"], "cancelled")
        ref = StreamRef.conversation(self.user, self.conv)
        [plan] = [r for r in view.all_messages(ref, with_notices=True) if r.type == "plan"]
        self.assertEqual(plan.detail["status"], "cancelled")

    async def test_a_plan_step_stopped_at_the_step_limit_ends_the_run_as_cancelled(self):
        import core.execution.pev_runner as pev
        self.patched(pev)
        set_user_session(self.user, provider="p", model="m", max_step_extensions=2, require_plan_approval=False)
        execution = self.execution(ExecutionStatus.PENDING)
        with patch.object(pev.planner_engine, "generate", new=AsyncMock(return_value=dict(PLAN))),                 patch.object(pev.verifier_engine, "verify", new=AsyncMock(side_effect=AssertionError("a stopped step is not verified"))):
            run = asyncio.create_task(pev.run_pev_execution(
                execution=execution, agent=self.engine_at_its_step_limit(execution), messages=[{"role": "user", "content": "go"}],
                finalizer=AsyncMock()))
            await self.until("execution.awaiting_step_extension", run)
            started = time.monotonic()
            await self.stop(execution)
            await asyncio.wait_for(run, 10)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(execution.status, ExecutionStatus.CANCELLED)
        client = await registry.connect()
        self.assertEqual(await client.hget(f"execution:{execution.execution_id}", "status"), "cancelled")


if __name__ == "__main__":
    unittest.main()
