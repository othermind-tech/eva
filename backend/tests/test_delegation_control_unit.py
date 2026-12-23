"""
G-003 / T-04 (2026-12-02, second pass): stopping one delegation, background delegations, and the list of a long conversation.

  1. the cancel token and the list of running delegations (core/progress/delegation.py)
  2. delegate_to_agent: stop one delegation (the run carries on), stop with the run, a delegation cut off, the closing record and frames
  3. background delegations: the fields on `started`, a stop of their own, they outlive the run's stop, the finish event, the conversation's
     Stop and POST /executions/{id}/cancel reach the right execution
  4. parallel_delegate (and coordinate, which runs the same child runner): one child stopped, the others finish
  5. the list: newest page, cursor, status filter, the cache, `status=running` reads nothing, running / interrupted / current tool
  6. the endpoints: the stop call and the list's query
"""
from __future__ import annotations

import asyncio
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core.execution.models import ExecutionStatus
from core.progress import delegation as dg
from core.record import delegations
from core.record.backend import StreamRef, get_backend
from core.record.recorder import RecordWriter


def _uid(p="dc"):
    return f"{p}-{uuid.uuid4().hex[:8]}"


class FakeShadow:
    def __init__(self):
        self.events = []

    async def append(self, payload):
        self.events.append(payload)

    def frames(self, event=None, call=None):
        return [e for e in self.events if e.get("type") == "subagent" and (event is None or e.get("event") == event)
                and (call is None or e.get("parent_call_id") == call)]


async def make_execution(user, shadow=None, mode="conversational", conversation_id=None, running=False):
    from core.execution import execution_registry
    ex = await execution_registry.create_execution_record(conversation_id=conversation_id or _uid("conv"), user_id=user, session_id="",
                                                           execution_mode=mode, execution_id=_uid("ex"))
    ex.shadow = shadow
    if running:
        ex.status = ExecutionStatus.RUNNING
    return ex


async def until(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


def say(text):
    return SimpleNamespace(type="text", content=text)


PLAN = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])


class Gate:
    """What a fake delegation waits for: released by the test, or stopped by its token (the real engine ends quietly when stopped)."""

    def __init__(self):
        self.event = asyncio.Event()
        self.said = asyncio.Event()
        self.engines = []

    def engine_class(self, steps=None):
        gate = self

        class Engine:
            def __init__(self, **kw):
                self.execution, self.sink, self.token = kw["execution"], kw.get("record_sink"), kw.get("cancel_token")
                self.kw = kw
                gate.engines.append(self)

            async def call(self, messages, stream=True):
                yield say("partial")
                gate.said.set()                                               # (the consumer has taken "partial" when it asks for the next chunk)
                if steps is not None:
                    async for chunk in steps(self):
                        yield chunk
                while not gate.event.is_set():
                    if self.token is not None and self.token.cancelled:
                        return                                             # stopped: the loop just ends
                    await asyncio.sleep(0.02)
                yield say(" and the rest")
        return Engine


class Base(unittest.IsolatedAsyncioTestCase):
    """Runs the real delegate_to_agent tool with a fake engine. One patch for the whole test, so tasks that overlap do not unpatch each other."""

    async def asyncSetUp(self):
        dg._LIVE.clear()
        self.gate = Gate()
        self.engine_cls = self.gate.engine_class()
        patches = [patch("core.providers.usability.resolve_child_target", return_value=PLAN),
                   patch("core.agent_engine.AgentEngine", lambda **kw: self.engine_cls(**kw))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(dg._LIVE.clear)

    async def start(self, parent, call_id="call-1", agent="scribe", args=None):
        from config.settings import set_user_session
        from tools.default.delegate_tool import DelegateToAgentTool
        set_user_session(parent.user_id, provider="openai", model="gpt-x")
        tool = DelegateToAgentTool()
        tool.execution = parent
        tool.call_id = call_id
        return asyncio.create_task(tool.run({"agent_name": agent, "task": "look it up", **(args or {})}))

    async def running(self, parent, n=1):
        self.assertTrue(await until(lambda: len(dg.live_lanes(parent.user_id, parent.conversation_id)) >= n), "the delegation never started")
        return dg.live_lanes(parent.user_id, parent.conversation_id)

    def rows(self, parent, **kw):
        return delegations.list_delegations(StreamRef.conversation(parent.user_id, parent.conversation_id), **kw)["delegations"]

    async def settled_rows(self, parent, want_status):
        ok = await until(lambda: any(r["status"] == want_status for r in self.rows(parent)))
        self.assertTrue(ok, [r["status"] for r in self.rows(parent)])
        return self.rows(parent)


# ---------------------------------------------------------------------------------------------------------------------
# 1. the token and the list of running delegations
# ---------------------------------------------------------------------------------------------------------------------

class TestToken(unittest.TestCase):

    def setUp(self):
        dg._LIVE.clear()
        self.addCleanup(dg._LIVE.clear)

    def test_a_token_is_cancelled_by_its_own_flag_or_by_what_it_is_built_on(self):
        run = SimpleNamespace(cancelled=False)
        token = dg.Token(run)
        self.assertFalse(token.cancelled)
        run.cancelled = True
        self.assertTrue(token.cancelled)                                   # the run's stop reaches it
        run.cancelled = False
        token.cancelled = True
        self.assertTrue(token.cancelled)                                   # its own stop
        self.assertFalse(run.cancelled)                                    # and does not reach the run
        self.assertFalse(dg.Token(None).cancelled)
        self.assertFalse(dg.Token(SimpleNamespace()).cancelled)           # a parent with no flag is not cancelled

    def test_registering_a_delegation_makes_it_addressable_by_its_owner_only(self):
        lane = SimpleNamespace(ref=SimpleNamespace(lane_id="dyn-a-12345678"))
        execution = SimpleNamespace(user_id="u1", conversation_id="c1")
        token = dg.Token()
        live = dg.register(execution, lane, parent_call_id="call-1", agent_name="a", token=token)
        self.assertEqual(set(dg.live_lanes("u1", "c1")), {"dyn-a-12345678"})
        self.assertEqual(dg.live_lanes("u2", "c1"), {})
        self.assertEqual(dg.live_lanes("u1", "c2"), {})
        self.assertIsNone(dg.request_cancel("u2", "c1", "dyn-a-12345678"))           # not someone else's
        self.assertIsNone(dg.request_cancel("u1", "c1", "dyn-other-00000000"))
        self.assertFalse(token.cancelled)
        self.assertIs(dg.request_cancel("u1", "c1", "dyn-a-12345678"), live)
        self.assertTrue(token.cancelled)
        dg.unregister(live)
        self.assertEqual(dg.live_lanes("u1", "c1"), {})
        self.assertIsNone(dg.request_cancel("u1", "c1", "dyn-a-12345678"))
        dg.unregister(None)                                                # harmless

    def test_a_delegation_with_no_lane_cannot_be_addressed(self):
        self.assertIsNone(dg.register(SimpleNamespace(user_id="u", conversation_id="c"), None, parent_call_id="x", agent_name="a", token=dg.Token()))

    def test_the_fields_a_client_gets(self):
        s = dg.started_fields(provider="p", model="m", description=None, parent_delegation=None, depth=1)
        self.assertEqual((s["background"], s["execution_id"]), (False, None))
        s = dg.started_fields(provider="p", model="m", description="d", parent_delegation="c", depth=2, background=True, execution_id="ex-9")
        self.assertEqual((s["background"], s["execution_id"]), (True, "ex-9"))
        f = dg.finished_fields(provider="p", model="m", started_monotonic=time.monotonic(), usage=dg.Usage(), status="cancelled")
        self.assertEqual(f["status"], "cancelled")
        self.assertNotIn("status", dg.finished_fields(provider="p", model="m", started_monotonic=time.monotonic(), usage=dg.Usage()))
        self.assertEqual([dg.outcome(success=True, cancelled=False), dg.outcome(success=False, cancelled=False), dg.outcome(success=False, cancelled=True),
                          dg.outcome(success=True, cancelled=True)], ["completed", "failed", "cancelled", "cancelled"])


# ---------------------------------------------------------------------------------------------------------------------
# 2. stop one delegation
# ---------------------------------------------------------------------------------------------------------------------

class TestStopOne(Base):

    async def test_a_delegation_that_runs_to_the_end_says_completed(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        await self.running(parent)
        self.gate.event.set()
        result = await task
        self.assertEqual(result.result["output"], "partial and the rest")
        self.assertNotIn("cancelled", result.result)
        shadow = parent.shadow
        started, done = shadow.frames("started")[0], shadow.frames("completed")[0]
        self.assertEqual((started["background"], started["execution_id"]), (False, None))
        self.assertEqual((done["status"], done["success"]), ("completed", True))
        rows = await self.settled_rows(parent, "completed")
        self.assertEqual((rows[0]["status"], rows[0]["background"]), ("completed", False))
        self.assertEqual(dg.live_lanes(parent.user_id, parent.conversation_id), {})

    async def test_the_started_frame_names_the_lane_the_stop_call_and_the_rows_use(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        lane_id = next(iter(await self.running(parent)))
        self.assertEqual(parent.shadow.frames("started")[0]["lane_id"], lane_id)
        self.assertTrue(await until(lambda: [r["lane_id"] for r in self.rows(parent)] == [lane_id]))       # the same id the list gives
        dg.request_cancel(parent.user_id, parent.conversation_id, parent.shadow.frames("started")[0]["lane_id"])   # and the stop works with it
        self.assertTrue((await asyncio.wait_for(task, 5)).result["cancelled"])

    async def test_a_run_with_no_stored_record_still_delegates_and_says_there_is_no_lane(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        parent.conversation_id = ""                                                           # nowhere to keep a record
        task = await self.start(parent)
        await until(lambda: parent.shadow.frames("started"))
        self.assertIsNone(parent.shadow.frames("started")[0]["lane_id"])
        self.assertEqual(dg._LIVE, {})                                                        # nothing can address it
        self.gate.event.set()
        self.assertEqual((await asyncio.wait_for(task, 5)).result["output"], "partial and the rest")

    async def test_a_failure_after_the_loop_still_unregisters_the_delegation(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        with patch("core.progress.coalesce.TextCoalescer.flush", side_effect=RuntimeError("boom")):
            task = await self.start(parent)
            await self.running(parent)
            self.gate.event.set()
            with self.assertRaises(RuntimeError):
                await asyncio.wait_for(task, 5)
        self.assertEqual(dg.live_lanes(parent.user_id, parent.conversation_id), {})

    async def test_stopping_one_ends_it_as_cancelled_and_the_run_carries_on(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        lane_id = next(iter(await self.running(parent)))
        self.assertTrue(await until(self.gate.said.is_set))                                   # it has said something
        live = dg.request_cancel(parent.user_id, parent.conversation_id, lane_id)
        self.assertIsNotNone(live)
        result = (await asyncio.wait_for(task, 5)).result
        # what the main agent is told: stopped by the user, with what the subagent had so far; the call itself returned (the run goes on)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["partial_output"], "partial")
        self.assertIn("Stopped by the user", result["error"])
        self.assertFalse(parent.cancel_token.cancelled)                                      # the run itself was not stopped
        frames = parent.shadow.frames(call="call-1")
        self.assertEqual([f["event"] for f in frames if f["event"] in ("failed", "completed")], ["failed", "completed"])
        for f in frames:
            if f["event"] in ("failed", "completed"):
                self.assertEqual(f["status"], "cancelled")
        self.assertFalse(parent.shadow.frames("completed")[0]["success"])
        rows = await self.settled_rows(parent, "cancelled")
        self.assertEqual((rows[0]["status"], rows[0]["final_text"], rows[0]["parent_call_id"]), ("cancelled", "partial", "call-1"))
        self.assertIsInstance(rows[0]["duration_ms"], int)
        self.assertEqual(dg.live_lanes(parent.user_id, parent.conversation_id), {})

    async def test_stopping_the_run_closes_the_delegation_as_cancelled_too(self):
        """The whole run is cancelled (the tool call is cancelled under it): the lane is closed, not left as 'running' for ever."""
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        await self.running(parent)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        rows = await self.settled_rows(parent, "cancelled")
        self.assertEqual(rows[0]["status"], "cancelled")
        self.assertEqual(dg.live_lanes(parent.user_id, parent.conversation_id), {})

    async def test_the_runs_own_stop_reaches_the_delegation_engine(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        await self.running(parent)
        parent.cancel_token.cancelled = True                                                 # what POST /cancel sets
        result = (await asyncio.wait_for(task, 5)).result
        self.assertTrue(result["cancelled"])
        engine = self.gate.engines[0]
        self.assertIsNotNone(engine.token)                                                   # the engine was given a token at all
        self.assertTrue(engine.token.cancelled)

    async def test_stopping_one_leaves_another_delegation_of_the_run_running(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        first, second = await self.start(parent, "call-a"), await self.start(parent, "call-b")
        lanes = await self.running(parent, 2)
        by_call = {live.parent_call_id: lane for lane, live in lanes.items()}
        dg.request_cancel(parent.user_id, parent.conversation_id, by_call["call-a"])
        self.assertTrue((await asyncio.wait_for(first, 5)).result["cancelled"])
        self.assertFalse(second.done())
        self.assertEqual(set(dg.live_lanes(parent.user_id, parent.conversation_id)), {by_call["call-b"]})
        self.gate.event.set()
        self.assertEqual((await asyncio.wait_for(second, 5)).result["output"], "partial and the rest")


# ---------------------------------------------------------------------------------------------------------------------
# 3. background delegations
# ---------------------------------------------------------------------------------------------------------------------

class TestBackground(Base):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.events = AsyncMock()
        patcher = patch("core.events_publisher.publish_user_event", self.events)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def background(self, parent, call_id="call-bg"):
        task = await self.start(parent, call_id, args={"background": True})
        result = (await asyncio.wait_for(task, 5)).result
        self.assertEqual(result["status"], "started_in_background")
        await self.running(parent)
        return result["execution_id"]

    async def test_the_started_frame_and_the_row_say_it_is_a_background_one_and_whose_execution(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        bg_id = await self.background(parent)
        started = parent.shadow.frames("started", call="call-bg")[0]
        self.assertEqual((started["background"], started["execution_id"]), (True, bg_id))
        self.assertEqual(started["lane_id"], next(iter(dg.live_lanes(parent.user_id, parent.conversation_id))))
        self.assertNotEqual(bg_id, parent.execution_id)
        row = self.rows(parent)[0]
        self.assertEqual((row["background"], row["execution_id"], row["status"]), (True, bg_id, "running"))
        self.gate.event.set()
        await until(lambda: not dg.live_lanes(parent.user_id, parent.conversation_id))

    async def test_it_keeps_running_when_the_run_is_stopped_and_has_a_token_of_its_own(self):
        parent = await make_execution(_uid("u"), FakeShadow(), running=True)
        bg_id = await self.background(parent)
        engine = self.gate.engines[0]
        self.assertIsNotNone(engine.token)
        parent.cancel_token.cancelled = True                                                 # the run is stopped ...
        await asyncio.sleep(0.2)
        self.assertFalse(engine.token.cancelled)                                             # ... the background delegation is not
        self.assertEqual(len(dg.live_lanes(parent.user_id, parent.conversation_id)), 1)
        self.gate.event.set()
        await until(lambda: not dg.live_lanes(parent.user_id, parent.conversation_id))
        self.assertEqual(self.rows(parent)[0]["status"], "completed")

    async def test_stopping_it_ends_it_as_cancelled_and_publishes_which_delegation_it_was(self):
        parent = await make_execution(_uid("u"), FakeShadow(), running=True)
        bg_id = await self.background(parent)
        lane_id = next(iter(dg.live_lanes(parent.user_id, parent.conversation_id)))
        dg.request_cancel(parent.user_id, parent.conversation_id, lane_id)
        await self.settled_rows(parent, "cancelled")
        self.assertTrue(await until(lambda: self.events.await_count >= 1))
        kw = self.events.await_args.kwargs
        self.assertEqual((kw["event"], kw["execution_id"], kw["user_id"]), ("execution.cancelled", bg_id, parent.user_id))
        self.assertEqual(kw["extra"], {"conversation_id": parent.conversation_id, "parent_call_id": "call-bg", "lane_id": lane_id,
                                       "background": True, "status": "cancelled"})
        from core.execution import execution_registry
        from core.execution.redis_registry import redis_execution_registry
        self.assertEqual(execution_registry.get_by_id(bg_id).status, ExecutionStatus.CANCELLED)
        self.assertEqual(await (await redis_execution_registry.connect()).hget(f"execution:{bg_id}", "status"), "cancelled")      # the broker agrees
        self.assertEqual(parent.status, ExecutionStatus.RUNNING)                             # the run that started it is untouched

    async def test_finishing_publishes_the_same_fields(self):
        parent = await make_execution(_uid("u"), FakeShadow(), running=True)
        bg_id = await self.background(parent)
        self.gate.event.set()
        self.assertTrue(await until(lambda: self.events.await_count >= 1))
        kw = self.events.await_args.kwargs
        self.assertEqual((kw["event"], kw["execution_id"]), ("execution.completed", bg_id))
        self.assertEqual((kw["extra"]["parent_call_id"], kw["extra"]["status"], kw["extra"]["background"]), ("call-bg", "completed", True))

    async def test_the_conversations_stop_stops_the_run_not_the_background_delegation(self):
        from core.execution import execution_registry
        parent = await make_execution(_uid("u"), FakeShadow(), running=True)
        bg_id = await self.background(parent)
        child = execution_registry.get_by_id(bg_id)
        self.assertEqual(child.status, ExecutionStatus.RUNNING)
        self.assertIs(execution_registry.get_latest(parent.conversation_id), child)          # (the child is the latest running one)
        self.assertTrue(await execution_registry.cancel_latest(parent.conversation_id))      # what POST /cancel does
        self.assertTrue(parent.cancel_token.cancelled)
        self.assertEqual(parent.status, ExecutionStatus.CANCELLED)
        self.assertFalse(child.cancel_token.cancelled)
        self.assertEqual(child.status, ExecutionStatus.RUNNING)
        self.gate.event.set()
        await until(lambda: not dg.live_lanes(parent.user_id, parent.conversation_id))

    async def test_the_conversations_stop_with_only_a_background_delegation_left_has_nothing_to_stop(self):
        from core.execution import execution_registry
        parent = await make_execution(_uid("u"), FakeShadow(), running=True)
        await self.background(parent)
        from core.execution.redis_registry import redis_execution_registry
        parent.status = ExecutionStatus.COMPLETED                                            # the run is over; the delegation is not
        await redis_execution_registry.mark_execution_running(parent.execution_id)
        await redis_execution_registry.mark_execution_finished(parent.execution_id)
        self.assertFalse(await execution_registry.cancel_latest(parent.conversation_id))
        self.assertFalse(execution_registry.get_by_id(parent.execution_id).cancel_token.cancelled)
        self.gate.event.set()
        await until(lambda: not dg.live_lanes(parent.user_id, parent.conversation_id))

    async def test_cancel_by_execution_id_reaches_that_execution_even_when_it_is_not_the_latest(self):
        from api import executions as api
        from core.execution import execution_registry
        parent = await make_execution(_uid("u"), FakeShadow(), running=True)
        bg_id = await self.background(parent)
        newer = await make_execution(parent.user_id, None, conversation_id=parent.conversation_id, running=True)
        self.assertIs(execution_registry.get_latest(parent.conversation_id), newer)
        await api.cancel_execution_by_id(bg_id, auth={"user_id": parent.user_id})
        self.assertTrue(execution_registry.get_by_id(bg_id).cancel_token.cancelled)
        self.assertFalse(newer.cancel_token.cancelled)
        self.assertFalse(parent.cancel_token.cancelled)
        await self.settled_rows(parent, "cancelled")                                         # and the delegation really stopped

    def test_get_by_id_finds_exactly_one_execution(self):
        from core.execution.registry import ExecutionRegistry
        reg = ExecutionRegistry()
        a, b = SimpleNamespace(execution_id="a"), SimpleNamespace(execution_id="b")
        reg._executions = {"c1": [a], "c2": [b]}
        self.assertIs(reg.get_by_id("b"), b)
        self.assertIsNone(reg.get_by_id("zzz"))


# ---------------------------------------------------------------------------------------------------------------------
# 4. parallel_delegate (coordinate runs the same child runner)
# ---------------------------------------------------------------------------------------------------------------------

class TestParallel(Base):

    async def child(self, parent, name, call_id):
        from tools.default import parallel_delegate_tool as pd
        view = pd._ExecutionView(parent, name, call_id)
        task = SimpleNamespace(agent_name=name, task="x", context=None)
        cfg = SimpleNamespace(max_steps=2, tools=[], system_prompt="s", provider=None, model=None, description=None)
        return asyncio.create_task(pd._run_one(task=task, view=view, cfg=cfg, provider="openai", model="gpt-x", api_key="", write_to_blackboard=False))

    async def test_one_child_can_be_stopped_and_the_others_finish(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        a, b = await self.child(parent, "alpha", "call-9#0"), await self.child(parent, "beta", "call-9#1")
        lanes = await self.running(parent, 2)
        await until(self.gate.said.is_set)
        by_call = {live.parent_call_id: lane for lane, live in lanes.items()}
        self.assertEqual(set(by_call), {"call-9#0", "call-9#1"})
        dg.request_cancel(parent.user_id, parent.conversation_id, by_call["call-9#0"])
        stopped = await asyncio.wait_for(a, 5)
        self.assertEqual((stopped["status"], stopped["partial_output"]), ("cancelled", "partial"))
        self.assertIn("Stopped by the user", stopped["error"])
        self.assertFalse(b.done())
        self.gate.event.set()
        finished = await asyncio.wait_for(b, 5)
        self.assertEqual((finished["status"], finished["output"]), ("completed", "partial and the rest"))
        frames = parent.shadow.frames(call="call-9#0")
        self.assertEqual([f["status"] for f in frames if f["event"] in ("failed", "completed")], ["cancelled", "cancelled"])
        self.assertEqual([f["status"] for f in parent.shadow.frames("completed", call="call-9#1")], ["completed"])
        rows = {r["parent_call_id"]: r["status"] for r in await self.settled_rows(parent, "cancelled")}
        self.assertEqual(rows, {"call-9#0": "cancelled", "call-9#1": "completed"})
        self.assertFalse(parent.cancel_token.cancelled)

    async def test_every_childs_started_frame_names_its_own_lane(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        a, b = await self.child(parent, "alpha", "call-9#0"), await self.child(parent, "beta", "call-9#1")
        lanes = await self.running(parent, 2)
        by_call = {live.parent_call_id: lane for lane, live in lanes.items()}
        for call, lane in by_call.items():
            self.assertEqual(parent.shadow.frames("started", call=call)[0]["lane_id"], lane)
        self.gate.event.set()
        await asyncio.wait_for(asyncio.gather(a, b), 5)

    async def test_the_runs_own_stop_reaches_every_child_engine(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        a, b = await self.child(parent, "alpha", "call-9#0"), await self.child(parent, "beta", "call-9#1")
        await self.running(parent, 2)
        await until(self.gate.said.is_set)
        parent.cancel_token.cancelled = True
        results = await asyncio.wait_for(asyncio.gather(a, b), 5)
        self.assertEqual([r["status"] for r in results], ["cancelled", "cancelled"])
        self.assertTrue(all(e.token is not None and e.token.cancelled for e in self.gate.engines))

    async def test_a_stopped_child_counts_as_not_completed_in_the_aggregates(self):
        """parallel_delegate and coordinate count every result whose status is not 'completed' as failed: a cancelled child does too."""
        import inspect
        from tools.default import coordinate_tool, parallel_delegate_tool
        self.assertIn('r.get("status") != "completed"', inspect.getsource(parallel_delegate_tool.ParallelDelegateTool.run))
        self.assertIn("total_tasks - completed", inspect.getsource(coordinate_tool.CoordinateTool.run))
        self.assertIn("from tools.default.parallel_delegate_tool import ParallelTask, _ExecutionView, _run_one", inspect.getsource(coordinate_tool))

    async def test_the_runs_stop_closes_every_child_lane(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        a, b = await self.child(parent, "alpha", "call-9#0"), await self.child(parent, "beta", "call-9#1")
        await self.running(parent, 2)
        both = asyncio.gather(a, b)
        both.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await both
        await until(lambda: len([r for r in self.rows(parent) if r["status"] == "cancelled"]) == 2)
        self.assertEqual([r["status"] for r in self.rows(parent)], ["cancelled", "cancelled"])
        # a child's row is written just before its lane is removed, so give the removal its turn
        await until(lambda: not dg.live_lanes(parent.user_id, parent.conversation_id))
        self.assertEqual(dg.live_lanes(parent.user_id, parent.conversation_id), {})


# ---------------------------------------------------------------------------------------------------------------------
# 5. the list
# ---------------------------------------------------------------------------------------------------------------------

async def write_lane(ref, lane_id, n, *, finished=True, status="completed", parent_call=None):
    w = RecordWriter(ref.lane(lane_id), execution_id="ex")
    await dg.record(w, "start", {"agent_name": "scribe", "parent_call_id": parent_call or f"call-{n}", "provider": "p", "model": "m", "description": None,
                                 "started_at": 1_800_000_000.0 + n, "parent_delegation": None, "depth": 1, "background": False, "execution_id": None})
    if finished:
        await dg.record(w, "end", {"agent_name": "scribe", "parent_call_id": parent_call or f"call-{n}", "status": status, "duration_ms": 10,
                                   "tokens": {"prompt": 1, "completion": 1}, "final_text": f"answer {n}"})
    return w


class CountingBackend:
    """Wraps the real backend and counts how many lanes were read."""

    def __init__(self, real):
        self.real, self.reads = real, []

    def __getattr__(self, name):
        return getattr(self.real, name)

    def iter_records(self, ref, **kw):
        if ref.kind == "lane":
            self.reads.append(ref.lane_id)
        return self.real.iter_records(ref, **kw)


class TestList(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        dg._LIVE.clear()
        delegations._ROWS.clear()
        self.addCleanup(dg._LIVE.clear)
        self.addCleanup(delegations._ROWS.clear)
        self.user, self.conv = _uid("u"), _uid("conv")
        self.ref = StreamRef.conversation(self.user, self.conv)

    async def build(self, count):
        self.lanes = {}
        for i in range(count):
            lane_id = f"dyn-scribe-{i:08x}"
            await write_lane(self.ref, lane_id, i)
            self.lanes[i] = lane_id
        # lane creation times that are far apart, newest = highest i (real folders created in one test run could tie)
        times = {lane: 1_800_000_000.0 + i for i, lane in self.lanes.items()}
        patcher = patch.object(get_backend(), "lane_times", return_value=times)
        patcher.start()
        self.addCleanup(patcher.stop)

    def counting(self):
        counting = CountingBackend(get_backend())
        patcher = patch("core.record.delegations.get_backend", return_value=counting)
        patcher.start()
        self.addCleanup(patcher.stop)
        return counting

    async def test_the_default_page_is_the_newest_100_of_a_long_conversation_not_the_first_100_by_name(self):
        await self.build(130)
        got = delegations.list_delegations(self.ref)
        self.assertEqual((len(got["delegations"]), got["total"]), (100, 130))
        calls = [r["parent_call_id"] for r in got["delegations"]]
        self.assertEqual(calls, [f"call-{i}" for i in range(30, 130)])                      # the newest 100, oldest first within the page
        self.assertEqual(got["next_before"], self.lanes[30])

    async def test_the_cursor_gives_the_next_older_page_without_overlap_and_ends(self):
        await self.build(130)
        first = delegations.list_delegations(self.ref)
        second = delegations.list_delegations(self.ref, before=first["next_before"])
        self.assertEqual([r["parent_call_id"] for r in second["delegations"]], [f"call-{i}" for i in range(0, 30)])
        self.assertIsNone(second["next_before"])
        seen = [r["lane_id"] for r in first["delegations"] + second["delegations"]]
        self.assertEqual((len(seen), len(set(seen))), (130, 130))

    async def test_a_small_limit_pages_through_everything(self):
        await self.build(7)
        seen, cursor, pages = [], None, 0
        while True:
            page = delegations.list_delegations(self.ref, limit=3, before=cursor)
            seen += [r["parent_call_id"] for r in page["delegations"]]
            pages += 1
            cursor = page["next_before"]
            if cursor is None:
                break
        self.assertEqual((pages, sorted(seen)), (3, sorted(f"call-{i}" for i in range(7))))

    async def test_an_exact_fit_has_no_next_page(self):
        await self.build(4)
        page = delegations.list_delegations(self.ref, limit=4)
        self.assertEqual((len(page["delegations"]), page["next_before"]), (4, None))

    async def test_a_page_is_never_longer_than_the_page_maximum(self):
        await self.build(5)
        with patch.object(delegations, "MAX_PAGE", 3):
            self.assertEqual(len(delegations.list_delegations(self.ref, limit=10)["delegations"]), 3)

    async def test_lanes_are_put_in_order_by_when_they_were_really_created(self):
        """No patched times here: the real backend's creation times decide which delegation is the newest."""
        for i in range(3):
            await write_lane(self.ref, f"dyn-scribe-0000{9 - i}000", i)                          # names in the opposite order to creation
            await asyncio.sleep(0.06)
        times = get_backend().lane_times(self.ref)
        self.assertEqual(set(times), {"dyn-scribe-00009000", "dyn-scribe-00008000", "dyn-scribe-00007000"})
        self.assertTrue(all(t > 1e9 for t in times.values()))
        self.assertTrue(times["dyn-scribe-00009000"] < times["dyn-scribe-00008000"] < times["dyn-scribe-00007000"], times)
        newest = delegations.list_delegations(self.ref, limit=1)["delegations"][0]
        self.assertEqual(newest["parent_call_id"], "call-2")

    async def test_a_cursor_that_is_not_a_delegation_is_refused(self):
        await self.build(3)
        with self.assertRaises(delegations.BadCursor):
            delegations.list_delegations(self.ref, before="dyn-nobody-00000000")

    async def test_the_limit_is_kept_between_1_and_the_page_maximum(self):
        await self.build(3)
        self.assertEqual(len(delegations.list_delegations(self.ref, limit=0)["delegations"]), 3)
        self.assertEqual(len(delegations.list_delegations(self.ref, limit=-5)["delegations"]), 1)
        self.assertEqual(delegations.MAX_PAGE, 200)

    async def test_status_filter_keeps_only_those_and_pages_over_the_rest(self):
        await self.build(6)
        await write_lane(self.ref, "dyn-scribe-000000f1", 100, status="failed")
        await write_lane(self.ref, "dyn-scribe-000000f2", 101, status="cancelled")
        times = {**{lane: 1_800_000_000.0 + i for i, lane in self.lanes.items()}, "dyn-scribe-000000f1": 1_800_000_100.0, "dyn-scribe-000000f2": 1_800_000_101.0}
        with patch.object(get_backend(), "lane_times", return_value=times):
            failed = delegations.list_delegations(self.ref, statuses=["failed"])
            both = delegations.list_delegations(self.ref, statuses=["failed", "cancelled"])
            done = delegations.list_delegations(self.ref, statuses=["completed"], limit=4)
        self.assertEqual([r["status"] for r in failed["delegations"]], ["failed"])
        self.assertEqual(sorted(r["status"] for r in both["delegations"]), ["cancelled", "failed"])
        self.assertEqual((len(done["delegations"]), done["total"]), (4, 8))                  # total is not affected by the filter
        self.assertIsNotNone(done["next_before"])

    async def test_a_finished_delegation_is_read_once_and_again_only_when_its_records_change(self):
        await self.build(5)
        counting = self.counting()
        delegations.list_delegations(self.ref)
        self.assertEqual(len(counting.reads), 5)
        delegations.list_delegations(self.ref)
        self.assertEqual(len(counting.reads), 5)                                              # the second list read nothing
        await write_lane(self.ref, self.lanes[2], 2, finished=False)                           # its records change (a second opening record)
        delegations.list_delegations(self.ref)
        self.assertEqual(counting.reads[5:], [self.lanes[2]])

    async def test_a_running_delegation_is_never_remembered_and_turns_into_what_it_became(self):
        await self.build(2)
        lane = RecordWriter(self.ref.lane("dyn-scribe-0000ffff"), execution_id="ex")
        await dg.record(lane, "start", {"agent_name": "scribe", "parent_call_id": "call-live", "started_at": 1_800_000_500.0, "depth": 1})
        live = dg.register(SimpleNamespace(user_id=self.user, conversation_id=self.conv), lane, parent_call_id="call-live", agent_name="scribe", token=dg.Token())
        self.assertEqual({r["parent_call_id"]: r["status"] for r in delegations.list_delegations(self.ref)["delegations"]}["call-live"], "running")
        self.assertEqual({r["parent_call_id"]: r["status"] for r in delegations.list_delegations(self.ref)["delegations"]}["call-live"], "running")
        await dg.record(lane, "end", {"agent_name": "scribe", "parent_call_id": "call-live", "status": "cancelled", "final_text": "x"})
        dg.unregister(live)
        self.assertEqual({r["parent_call_id"]: r["status"] for r in delegations.list_delegations(self.ref)["delegations"]}["call-live"], "cancelled")

    async def test_a_row_seen_as_running_is_not_remembered_as_running(self):
        """A delegation cut off by a restart has the same records it had while it ran: the list must not go on saying 'running'."""
        lane = await write_lane(self.ref, "dyn-scribe-0000abab", 5, finished=False)
        live = dg.register(SimpleNamespace(user_id=self.user, conversation_id=self.conv), lane, parent_call_id="call-5", agent_name="scribe", token=dg.Token())
        self.assertEqual(delegations.list_delegations(self.ref)["delegations"][0]["status"], "running")
        dg.unregister(live)                                                                  # the process is gone; the records did not change
        self.assertEqual(delegations.list_delegations(self.ref)["delegations"][0]["status"], "interrupted")

    async def test_a_daemon_runs_running_delegation_is_found_under_the_daemon_id(self):
        daemon_id, run_id = _uid("daemon"), _uid("run")
        run = StreamRef.daemon_run(self.user, daemon_id, run_id)
        lane = await write_lane(run, "dyn-scribe-0000dada", 6, finished=False)
        live = dg.register(SimpleNamespace(user_id=self.user, conversation_id=daemon_id), lane, parent_call_id="call-6", agent_name="scribe", token=dg.Token())
        self.assertEqual(delegations.list_delegations(run)["delegations"][0]["status"], "running")
        self.assertEqual([r["lane_id"] for r in delegations.list_delegations(run, statuses=["running"])["delegations"]], ["dyn-scribe-0000dada"])
        dg.unregister(live)
        self.assertEqual(delegations.list_delegations(run)["delegations"][0]["status"], "interrupted")

    async def test_status_running_reads_no_lane_at_all_when_nothing_runs(self):
        await self.build(20)
        counting = self.counting()
        got = delegations.list_delegations(self.ref, statuses=["running"])
        self.assertEqual((got["delegations"], got["total"], counting.reads), ([], 20, []))

    async def test_status_running_reads_only_the_running_lanes(self):
        await self.build(20)
        lane = await write_lane(self.ref, "dyn-scribe-0000eeee", 99, finished=False)
        live = dg.register(SimpleNamespace(user_id=self.user, conversation_id=self.conv), lane, parent_call_id="call-99", agent_name="scribe", token=dg.Token())
        counting = self.counting()
        got = delegations.list_delegations(self.ref, statuses=["running"])
        self.assertEqual([r["lane_id"] for r in got["delegations"]], ["dyn-scribe-0000eeee"])
        self.assertEqual(counting.reads, ["dyn-scribe-0000eeee"])
        self.assertEqual(got["total"], 21)
        dg.unregister(live)

    async def test_another_users_or_conversations_running_delegation_is_not_this_ones(self):
        await self.build(1)
        lane = await write_lane(self.ref, "dyn-scribe-0000dddd", 98, finished=False)
        dg.register(SimpleNamespace(user_id="someone-else", conversation_id=self.conv), lane, parent_call_id="call-98", agent_name="scribe", token=dg.Token())
        dg.register(SimpleNamespace(user_id=self.user, conversation_id="another-conversation"), lane, parent_call_id="call-98", agent_name="scribe", token=dg.Token())
        row = [r for r in delegations.list_delegations(self.ref)["delegations"] if r["parent_call_id"] == "call-98"][0]
        self.assertEqual(row["status"], "interrupted")

    async def test_a_delegation_that_never_ended_and_runs_nowhere_is_interrupted_not_running(self):
        await self.build(1)
        await write_lane(self.ref, "dyn-scribe-0000cccc", 97, finished=False)
        row = [r for r in delegations.list_delegations(self.ref)["delegations"] if r["parent_call_id"] == "call-97"][0]
        self.assertEqual((row["status"], row["current_tool"]), ("interrupted", None))
        self.assertEqual([r["status"] for r in delegations.list_delegations(self.ref, statuses=["interrupted"])["delegations"]], ["interrupted"])

    async def test_a_running_row_says_how_many_steps_and_which_tool_it_is_in(self):
        lane = RecordWriter(self.ref.lane("dyn-scribe-0000bbbb"), execution_id="ex")
        await dg.record(lane, "start", {"agent_name": "scribe", "parent_call_id": "call-s", "started_at": 1_800_000_000.0, "depth": 1})
        live = dg.register(SimpleNamespace(user_id=self.user, conversation_id=self.conv), lane, parent_call_id="call-s", agent_name="scribe", token=dg.Token())

        def row():
            return delegations.list_delegations(self.ref)["delegations"][0]
        self.assertEqual((row()["steps"], row()["current_tool"]), (0, None))
        await lane.model_call({"provider": "p", "model": "m", "text": "thinking", "tool_calls": [{"id": "t1", "name": "web_search", "arguments": {}}]})
        self.assertEqual((row()["steps"], row()["current_tool"], row()["status"]), (1, "web_search", "running"))
        await lane.tool_results([], [(SimpleNamespace(call_id="t1", tool_name="web_search", arguments={}), {"ok": True})])
        self.assertEqual((row()["steps"], row()["current_tool"]), (1, None))                  # the tool answered: the model is working again
        await lane.model_call({"provider": "p", "model": "m", "text": None, "tool_calls": [{"id": "t2", "name": "http_get", "arguments": {}},
                                                                                           {"id": "t3", "name": "read_file", "arguments": {}}]})
        self.assertEqual((row()["steps"], row()["current_tool"]), (2, "read_file"))
        await lane.background_call(purpose="summary", provider="p", model="m", text="s")      # a model call on the side is not a step
        self.assertEqual(row()["steps"], 2)
        dg.unregister(live)

    async def test_a_finished_row_has_no_current_tool(self):
        await self.build(1)
        row = delegations.list_delegations(self.ref)["delegations"][0]
        self.assertEqual((row["status"], row["current_tool"], row["execution_id"]), ("completed", None, None))


# ---------------------------------------------------------------------------------------------------------------------
# 6. the endpoints
# ---------------------------------------------------------------------------------------------------------------------

class TestEndpoints(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        dg._LIVE.clear()
        delegations._ROWS.clear()
        self.addCleanup(dg._LIVE.clear)

    async def conversation(self, user):
        from core.db.models import User
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            if not await db.get(User, user):
                db.add(User(id=user, email=f"{user}@test.local", username=user, password_hash="x"))
                await db.commit()
            return (await DBRepo.create_conversation(db, user_id=user, title="dlg")).id

    async def test_the_stop_call(self):
        from api import delegations as api
        from core.db.session import AsyncSessionLocal
        user, intruder = _uid("u"), _uid("u")
        conv = await self.conversation(user)
        await self.conversation(intruder)
        ref = StreamRef.conversation(user, conv)
        lane = await write_lane(ref, "dyn-scribe-0000aaaa", 1, finished=False)
        token = dg.Token()
        live = dg.register(SimpleNamespace(user_id=user, conversation_id=conv), lane, parent_call_id="call-1", agent_name="scribe", token=token)
        await write_lane(ref, "dyn-scribe-0000a001", 2)                                       # a finished one
        async with AsyncSessionLocal() as db:
            for who, lane_id, code in ((intruder, "dyn-scribe-0000aaaa", 404), (user, "dyn-nobody-00000000", 404), (user, "../x", 404),
                                       (user, "dyn-scribe-0000a001", 409)):
                with self.assertRaises(HTTPException) as caught:
                    await api.cancel_delegation(conv, lane_id, auth={"user_id": who}, db=db)
                self.assertEqual(caught.exception.status_code, code, (who, lane_id))
            self.assertIn("completed", caught.exception.detail)
            self.assertFalse(token.cancelled)                                                  # none of those stopped it
            got = await api.cancel_delegation(conv, "dyn-scribe-0000aaaa", auth={"user_id": user}, db=db)
            self.assertEqual((got.lane_id, got.parent_call_id, got.status), ("dyn-scribe-0000aaaa", "call-1", "cancelling"))
            self.assertTrue(token.cancelled)
            again = await api.cancel_delegation(conv, "dyn-scribe-0000aaaa", auth={"user_id": user}, db=db)          # asking twice is fine
            self.assertEqual(again.status, "cancelling")
        dg.unregister(live)
        async with AsyncSessionLocal() as db:
            with self.assertRaises(HTTPException) as caught:
                await api.cancel_delegation(conv, "dyn-scribe-0000aaaa", auth={"user_id": user}, db=db)             # it is not running now
            self.assertEqual(caught.exception.status_code, 409)
            self.assertIn("interrupted", caught.exception.detail)

    async def test_the_list_takes_status_limit_and_before(self):
        from api import delegations as api
        from core.db.session import AsyncSessionLocal
        user = _uid("u")
        conv = await self.conversation(user)
        ref = StreamRef.conversation(user, conv)
        for i in range(5):
            await write_lane(ref, f"dyn-scribe-0000{i:04x}", i, status="failed" if i % 2 else "completed")
        times = {f"dyn-scribe-0000{i:04x}": 1_800_000_000.0 + i for i in range(5)}
        with patch.object(get_backend(), "lane_times", return_value=times):
            async with AsyncSessionLocal() as db:
                page = await api.conversation_delegations(conv, status=None, limit=2, before=None, auth={"user_id": user}, db=db)
                self.assertEqual(([d.parent_call_id for d in page.delegations], page.total, page.next_before), (["call-3", "call-4"], 5, "dyn-scribe-00000003"))
                older = await api.conversation_delegations(conv, status=None, limit=2, before=page.next_before, auth={"user_id": user}, db=db)
                self.assertEqual([d.parent_call_id for d in older.delegations], ["call-1", "call-2"])
                failed = await api.conversation_delegations(conv, status="failed", limit=100, before=None, auth={"user_id": user}, db=db)
                self.assertEqual([d.status for d in failed.delegations], ["failed", "failed"])
                running = await api.conversation_delegations(conv, status="running", limit=100, before=None, auth={"user_id": user}, db=db)
                self.assertEqual((running.delegations, running.total), ([], 5))
                for kwargs, code in (({"status": "sleeping"}, 422), ({"before": "dyn-nobody-00000000"}, 400)):
                    with self.assertRaises(HTTPException) as caught:
                        await api.conversation_delegations(conv, **{"status": None, "limit": 10, "before": None, **kwargs}, auth={"user_id": user}, db=db)
                    self.assertEqual(caught.exception.status_code, code)

    def test_the_status_filter_accepts_several_and_refuses_unknown(self):
        from api import delegations as api
        self.assertIsNone(api._statuses(None))
        self.assertIsNone(api._statuses(""))
        self.assertEqual(api._statuses("running, failed"), ["running", "failed"])
        for status in ("sleeping", "running,nope"):
            with self.assertRaises(HTTPException):
                api._statuses(status)
        for status in delegations.STATUSES:
            self.assertEqual(api._statuses(status), [status])

    async def test_the_daemon_run_list_takes_the_same_query_over_http(self):
        from api import delegations as api
        from core.auth.dependencies import get_current_auth
        user, daemon_id, run_id = _uid("u"), _uid("daemon"), _uid("run")
        ref = StreamRef.daemon_run(user, daemon_id, run_id)
        for i in range(3):
            await write_lane(ref, f"dyn-scribe-0000{i:04x}", i)
        registry = MagicMock()
        registry.get = AsyncMock(return_value=SimpleNamespace(id=daemon_id, name="nightly"))
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[get_current_auth] = lambda: {"user_id": user, "session_id": "s"}
        times = {f"dyn-scribe-0000{i:04x}": 1_800_000_000.0 + i for i in range(3)}
        with patch.object(api, "daemon_registry", registry), patch.object(get_backend(), "lane_times", return_value=times), TestClient(app) as c:
            body = c.get(f"/daemons/nightly/runs/{run_id}/delegations?limit=2").json()
            self.assertEqual(([d["parent_call_id"] for d in body["delegations"]], body["total"], body["next_before"]), (["call-1", "call-2"], 3, "dyn-scribe-00000001"))
            older = c.get(f"/daemons/nightly/runs/{run_id}/delegations?limit=2&before={body['next_before']}").json()
            self.assertEqual([d["parent_call_id"] for d in older["delegations"]], ["call-0"])
            for bad in ("limit=0", "limit=201", "status=sleeping"):
                self.assertEqual(c.get(f"/daemons/nightly/runs/{run_id}/delegations?{bad}").status_code, 422, bad)
            self.assertEqual(c.get(f"/daemons/nightly/runs/{run_id}/delegations?before=nobody").status_code, 400)
            self.assertEqual(c.get(f"/daemons/nightly/runs/{run_id}/delegations?status=running").json()["delegations"], [])

    def test_the_stop_route_is_a_post_on_the_delegation(self):
        from api import delegations as api
        routes = {(r.path, tuple(sorted(r.methods))) for r in api.router.routes}
        self.assertIn(("/conversations/{conversation_id}/delegations/{lane_id}/cancel", ("POST",)), routes)


if __name__ == "__main__":
    unittest.main()
