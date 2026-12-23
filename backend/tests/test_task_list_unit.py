"""
T-04: the live checklist of a run (core/progress/tasks.py, tools/default/task_tools.py).

  1. what a model may send: lenient where it can be, a plain refusal where it cannot
  2. the lists of a run, the `tasks` event, and the end-of-run rule (an open item becomes not_finished)
  3. the plan's steps as the same checklist (PlanTaskTracker) and the plan runner adapter
  4. the tool through the real dispatcher; no approval; one list per agent
  5. plan mode has no tool; the event is forwarded by the stream buffer and replayed by the trace
  6. the real runner closes the lists when a run ends; a background subagent's list reaches the parent's stream
"""
from __future__ import annotations

import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.progress import tasks as T
from core.progress.tasks import PlanTaskTracker, TaskListError, close, close_open_lists, set_list, validate
from core.types import StepProgressChunk, TasksChunk


class FakeShadow:
    def __init__(self, fail=False):
        self.events, self.fail = [], fail

    async def append(self, payload):
        if self.fail:
            raise RuntimeError("stream gone")
        self.events.append(payload)


def run_of(shadow=None, agent=None):
    ex = SimpleNamespace(task_lists={}, shadow=shadow)
    if agent:
        ex.caller_agent_name = agent
    return ex


# ---------------------------------------------------------------------------------------------------------------------
# 1. what a model sends
# ---------------------------------------------------------------------------------------------------------------------

class TestValidate(unittest.TestCase):

    def test_a_good_list_gets_sequential_ids(self):
        out = validate([{"title": "Read", "status": "done"}, {"title": "Fix", "status": "in_progress"}, {"title": "Test"}])
        self.assertEqual(out, [{"id": 1, "title": "Read", "status": "done"}, {"id": 2, "title": "Fix", "status": "in_progress"},
                               {"id": 3, "title": "Test", "status": "pending"}])

    def test_lenient_about_wording(self):
        out = validate(["just a string", {"title": "  spaced \n  out  ", "status": "Completed"}, {"title": "x", "status": "In-Progress"},
                        {"title": "y", "status": "cancelled"}, {"title": "", "status": "done"}, {"title": None}])
        self.assertEqual([(t["title"], t["status"]) for t in out],
                         [("just a string", "pending"), ("spaced out", "done"), ("x", "in_progress"), ("y", "dropped")])

    def test_synonyms(self):
        for word, want in (("todo", "pending"), ("doing", "in_progress"), ("active", "in_progress"), ("complete", "done"), ("finished", "done"),
                           ("canceled", "dropped"), ("removed", "dropped"), ("deleted", "dropped")):
            with self.subTest(word):
                self.assertEqual(validate([{"title": "t", "status": word}])[0]["status"], want)

    def test_long_titles_are_cut(self):
        self.assertEqual(len(validate([{"title": "a" * 900}])[0]["title"]), T.MAX_TITLE_CHARS)

    def test_the_empty_list_is_allowed_and_clears(self):
        self.assertEqual(validate([]), [])

    def test_what_is_refused_says_why_in_words_for_the_model(self):
        cases = [(None, "whole list"), ("not a list", "list of"), (5, "list of"), ([5], "object"), ([{"title": "a", "status": "wip"}], "not one of"),
                 ([{"title": "a", "status": "in_progress"}, {"title": "b", "status": "in_progress"}], "Only one"),
                 ([{"title": f"t{i}"} for i in range(T.MAX_ITEMS + 1)], "at most")]
        for raw, text in cases:
            with self.subTest(str(raw)[:30]), self.assertRaises(TaskListError) as caught:
                validate(raw)
            self.assertIn(text, str(caught.exception))

    def test_exactly_the_maximum_is_fine(self):
        self.assertEqual(len(validate([{"title": f"t{i}"} for i in range(T.MAX_ITEMS)])), T.MAX_ITEMS)

    def test_counts(self):
        c = T.counts(validate([{"title": "a", "status": "done"}, {"title": "b", "status": "done"}, {"title": "c"}]))
        self.assertEqual(c, {"total": 3, "done": 2, "pending": 1})


# ---------------------------------------------------------------------------------------------------------------------
# 2. the lists of a run, the event, the end of the run
# ---------------------------------------------------------------------------------------------------------------------

class TestLists(unittest.IsolatedAsyncioTestCase):

    async def test_setting_a_list_keeps_it_and_pushes_the_whole_list(self):
        shadow = FakeShadow()
        ex = run_of(shadow)
        out = await set_list(ex, [{"title": "a"}, {"title": "b", "status": "in_progress"}])
        self.assertEqual(ex.task_lists[("orchestrator", None)], out)
        self.assertEqual(shadow.events, [{"type": "tasks", "agent": "orchestrator", "parent_call_id": None, "tasks": out, "source": "tool", "final": False}])
        await set_list(ex, [{"title": "a", "status": "done"}])
        self.assertEqual(len(shadow.events[-1]["tasks"]), 1)                       # replaced, not merged
        self.assertEqual(T.current(ex), [{"id": 1, "title": "a", "status": "done"}])

    async def test_the_event_has_the_same_keys_as_the_chunk(self):
        event = T.payload("a", [{"id": 1, "title": "x", "status": "done"}])
        self.assertEqual(set(event), set(TasksChunk(agent="a", tasks=[]).__dict__))

    async def test_a_bad_list_changes_nothing_and_pushes_nothing(self):
        shadow = FakeShadow()
        ex = run_of(shadow)
        await set_list(ex, [{"title": "a"}])
        with self.assertRaises(TaskListError):
            await set_list(ex, [{"title": "a", "status": "nope"}])
        self.assertEqual(len(shadow.events), 1)
        self.assertEqual(T.current(ex)[0]["title"], "a")

    async def test_no_stream_or_a_broken_one_never_stops_the_run(self):
        for shadow in (None, FakeShadow(fail=True)):
            ex = run_of(shadow)
            self.assertEqual(len(await set_list(ex, [{"title": "a"}])), 1)
            await close_open_lists(ex)

    async def test_an_execution_without_a_record_still_works(self):
        ex = SimpleNamespace(shadow=FakeShadow())
        await set_list(ex, [{"title": "a"}])
        self.assertEqual(ex.task_lists[("orchestrator", None)][0]["title"], "a")

    async def test_each_agent_has_its_own_list(self):
        shadow = FakeShadow()
        ex = run_of(shadow)
        await set_list(ex, [{"title": "main"}])
        ex.caller_agent_name = "researcher"
        await set_list(ex, [{"title": "sub 1"}, {"title": "sub 2"}])
        ex.caller_agent_name = "orchestrator"
        self.assertEqual([t["title"] for t in T.current(ex)], ["main"])
        self.assertEqual([t["title"] for t in T.current(ex, "researcher")], ["sub 1", "sub 2"])
        self.assertEqual([e["agent"] for e in shadow.events], ["orchestrator", "researcher"])

    async def test_close_marks_only_open_items(self):
        out, changed = close([{"id": 1, "title": "a", "status": "done"}, {"id": 2, "title": "b", "status": "in_progress"},
                              {"id": 3, "title": "c", "status": "pending"}, {"id": 4, "title": "d", "status": "dropped"}])
        self.assertTrue(changed)
        self.assertEqual([t["status"] for t in out], ["done", "not_finished", "not_finished", "dropped"])
        self.assertEqual(close(out), (out, False))

    async def test_the_end_of_a_run_closes_every_agents_open_items_once(self):
        shadow = FakeShadow()
        ex = run_of(shadow)
        await set_list(ex, [{"title": "a", "status": "done"}, {"title": "b", "status": "in_progress"}])
        ex.caller_agent_name = "helper"
        await set_list(ex, [{"title": "c", "status": "done"}])
        before = len(shadow.events)
        await close_open_lists(ex)
        final = shadow.events[before:]
        self.assertEqual(len(final), 1)                                            # the helper's list had nothing open
        self.assertEqual((final[0]["agent"], final[0]["final"]), ("orchestrator", True))
        self.assertEqual([t["status"] for t in final[0]["tasks"]], ["done", "not_finished"])
        await close_open_lists(ex)
        self.assertEqual(len(shadow.events), before + 1)                           # a second call says nothing
        self.assertEqual(T.current(ex, "orchestrator")[1]["status"], "not_finished")

    async def test_closing_an_execution_that_never_had_a_list_does_nothing(self):
        shadow = FakeShadow()
        await close_open_lists(run_of(shadow))
        await close_open_lists(SimpleNamespace())
        self.assertEqual(shadow.events, [])


# ---------------------------------------------------------------------------------------------------------------------
# 3. the plan's steps as the checklist
# ---------------------------------------------------------------------------------------------------------------------

def plan_chunk(status, index=0, total=3, steps=None, **kw):
    return StepProgressChunk(step_index=index, total_steps=total, step_status=status, plan_steps=steps, **kw)


def steps_of(*titles):
    return [{"index": i, "title": t, "description": "", "tool_hint": None} for i, t in enumerate(titles)]


class TestPlanTracker(unittest.TestCase):

    def statuses(self, items):
        return [t["status"] for t in items]

    def test_nothing_until_there_is_a_plan(self):
        tr = PlanTaskTracker()
        self.assertIsNone(tr.feed(plan_chunk("planning", total=0)))
        self.assertIsNone(tr.feed(plan_chunk("running", 0)))

    def test_a_whole_plan_from_start_to_end(self):
        tr = PlanTaskTracker()
        got = tr.feed(plan_chunk("planning", steps=steps_of("Read", "Fix", "Test")))
        self.assertEqual([(t["id"], t["title"], t["status"]) for t in got], [(1, "Read", "pending"), (2, "Fix", "pending"), (3, "Test", "pending")])
        self.assertEqual(self.statuses(tr.feed(plan_chunk("running", 0))), ["in_progress", "pending", "pending"])
        self.assertIsNone(tr.feed(plan_chunk("verifying", 0)))                     # still in progress: nothing new to say
        self.assertEqual(self.statuses(tr.feed(plan_chunk("completed", 0))), ["done", "pending", "pending"])
        tr.feed(plan_chunk("running", 1))
        self.assertEqual(self.statuses(tr.feed(plan_chunk("skipped", 1))), ["done", "skipped", "pending"])
        tr.feed(plan_chunk("running", 2))
        self.assertEqual(self.statuses(tr.feed(plan_chunk("failed", 2))), ["done", "skipped", "failed"])
        self.assertIsNone(tr.feed(plan_chunk("plan_complete", 2)))                 # nothing was left open: nothing to add

    def test_a_replan_keeps_the_steps_up_to_the_failed_one_and_adds_the_new_ones(self):
        tr = PlanTaskTracker()
        tr.feed(plan_chunk("planning", steps=steps_of("A", "B", "C")))
        tr.feed(plan_chunk("completed", 0))
        tr.feed(plan_chunk("running", 1))
        tr.feed(plan_chunk("failed", 1))
        self.assertIsNone(tr.feed(plan_chunk("replanning", 1, replan_reason="x")))                 # the first emission has no steps
        got = tr.feed(plan_chunk("replanning", 1, total=4, steps=steps_of("B2", "C2")))
        self.assertEqual([(t["id"], t["title"], t["status"]) for t in got],
                         [(1, "A", "done"), (2, "B", "failed"), (3, "B2", "pending"), (4, "C2", "pending")])

    def test_an_edited_plan_replaces_the_list(self):
        tr = PlanTaskTracker()
        tr.feed(plan_chunk("planning", steps=steps_of("A", "B")))
        got = tr.feed(plan_chunk("planning", steps=steps_of("A", "B", "C")))
        self.assertEqual(len(got), 3)

    def test_the_end_closes_what_is_open(self):
        tr = PlanTaskTracker()
        tr.feed(plan_chunk("planning", steps=steps_of("A", "B", "C")))
        tr.feed(plan_chunk("completed", 0))
        tr.feed(plan_chunk("running", 1))
        got = tr.feed(plan_chunk("cancelled", 1))
        self.assertEqual(self.statuses(got), ["done", "not_finished", "not_finished"])
        self.assertIsNone(tr.finish())

    def test_a_plan_that_completes_with_everything_done_has_nothing_to_close(self):
        tr = PlanTaskTracker()
        tr.feed(plan_chunk("planning", steps=steps_of("A")))
        tr.feed(plan_chunk("completed", 0))
        self.assertIsNone(tr.feed(plan_chunk("plan_complete", 0)))

    def test_odd_events_are_ignored(self):
        tr = PlanTaskTracker()
        tr.feed(plan_chunk("planning", steps=steps_of("A")))
        for index in (None, -1, 99, "x"):
            self.assertIsNone(tr.feed(plan_chunk("running", index)))
        self.assertIsNone(tr.feed(plan_chunk("awaiting_plan_approval")))
        self.assertIsNone(tr.feed(plan_chunk("replan_skipped")))

    def test_steps_without_a_title_use_the_description_or_a_number(self):
        tr = PlanTaskTracker()
        got = tr.feed(plan_chunk("planning", steps=[{"index": 0, "title": "", "description": "do the thing"}, {"index": 1}]))
        self.assertEqual([t["title"] for t in got], ["do the thing", "Step 2"])


class TestPlanRunnerAdapter(unittest.IsolatedAsyncioTestCase):
    """The real _pev_stream wrapper around a replaced inner stream: the checklist comes out of the plan's own events."""

    async def collect(self, inner, tracker_feed=None):
        import core.execution.pev_runner as pr

        async def fake_inner(**kw):
            for c in inner:
                yield c

        out = []
        with patch.object(pr, "_pev_stream_inner", fake_inner), patch.object(pr, "_record_final_plan", new=AsyncMock()):
            if tracker_feed is not None:
                with patch.object(PlanTaskTracker, "feed", tracker_feed):
                    async for c in pr._pev_stream(execution=SimpleNamespace(), agent=None, base_messages=[], user_id="u", require_plan_approval=False):
                        out.append(c)
            else:
                async for c in pr._pev_stream(execution=SimpleNamespace(), agent=None, base_messages=[], user_id="u", require_plan_approval=False):
                    out.append(c)
        return out

    async def test_the_checklist_follows_the_plan_and_ends_final(self):
        inner = [plan_chunk("planning", steps=steps_of("A", "B")), plan_chunk("running", 0), plan_chunk("completed", 0),
                 plan_chunk("running", 1), plan_chunk("failed", 1), plan_chunk("plan_complete", 1)]
        out = await self.collect(inner)
        steps = [c for c in out if isinstance(c, StepProgressChunk)]
        tasks = [c for c in out if isinstance(c, TasksChunk)]
        self.assertEqual(len(steps), len(inner))                                   # the plan's own events are untouched
        self.assertTrue(all(c.source == "plan" and c.agent == "orchestrator" for c in tasks))
        self.assertEqual([[t["status"] for t in c.tasks] for c in tasks],
                         [["pending", "pending"], ["in_progress", "pending"], ["done", "pending"], ["done", "in_progress"], ["done", "failed"]])
        self.assertFalse(tasks[-1].final)
        self.assertEqual(out.index(tasks[0]), out.index(steps[0]) + 1)             # right after the event that caused it

    async def test_a_cancelled_plan_ends_with_a_final_event(self):
        out = await self.collect([plan_chunk("planning", steps=steps_of("A", "B")), plan_chunk("running", 0), plan_chunk("cancelled", 0)])
        last = [c for c in out if isinstance(c, TasksChunk)][-1]
        self.assertTrue(last.final)
        self.assertEqual([t["status"] for t in last.tasks], ["not_finished", "not_finished"])

    async def test_a_failing_checklist_never_stops_the_plan(self):
        def boom(self, chunk):
            raise RuntimeError("bug")
        inner = [plan_chunk("planning", steps=steps_of("A")), plan_chunk("completed", 0), plan_chunk("plan_complete", 0)]
        out = await self.collect(inner, tracker_feed=boom)
        self.assertEqual(len([c for c in out if isinstance(c, StepProgressChunk)]), 3)
        self.assertEqual([c for c in out if isinstance(c, TasksChunk)], [])


# ---------------------------------------------------------------------------------------------------------------------
# 4. the tool through the real dispatcher
# ---------------------------------------------------------------------------------------------------------------------

def _uid(p="tk"):
    return f"{p}-{uuid.uuid4().hex[:8]}"


async def _execution(user_id, shadow=None, agent=None):
    from core.execution import execution_registry
    from core.execution.models import ExecutionStatus
    from core.execution.redis_registry import redis_execution_registry
    ex = await execution_registry.create_execution_record(
        conversation_id=_uid("conv"), user_id=user_id, session_id="", execution_mode="conversational", execution_id=_uid("ex"))
    ex.status = ExecutionStatus.RUNNING
    await redis_execution_registry.mark_execution_running(ex.execution_id)
    ex.shadow = shadow
    if agent:
        ex.caller_agent_name = agent
    return ex


class TestTheTool(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        self.reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        self.user = _uid("u")

    async def call(self, ex, arguments, mode="auto"):
        from config.settings import set_user_session
        from core.tools.dispatcher import ToolDispatcher
        set_user_session(self.user, provider="openai", model="gpt-x", tool_approval_mode=mode)
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=True)) as gate:
            result = await ToolDispatcher.execute_tool(call_id=_uid("c"), tool_name="task_list", arguments=arguments,
                                                       tool_classes=self.reg.all_tools(), execution_metadata={"execution": ex})
        self.asked = gate.await_count
        return result

    def body(self, result):
        out = result.output
        return out.result if hasattr(out, "result") else out

    async def test_a_list_is_kept_shown_and_returned(self):
        from core.types import ToolExecutionStatus
        shadow = FakeShadow()
        ex = await _execution(self.user, shadow)
        r = await self.call(ex, {"tasks": [{"title": "Read the code", "status": "in_progress"}, {"title": "Fix it"}]})
        self.assertEqual(r.status, ToolExecutionStatus.SUCCESS)
        body = self.body(r)
        self.assertEqual(body["counts"], {"total": 2, "in_progress": 1, "pending": 1})
        self.assertTrue(body["changed"])
        self.assertEqual(len(shadow.events), 1)
        self.assertEqual(shadow.events[0]["tasks"], body["tasks"])

    async def test_it_never_asks_the_user_in_any_mode(self):
        for mode in ("auto", "always_ask", "per_conversation"):
            ex = await _execution(self.user, FakeShadow())
            await self.call(ex, {"tasks": [{"title": "a"}]}, mode)
            self.assertEqual(self.asked, 0, mode)

    async def test_reading_back_changes_nothing(self):
        shadow = FakeShadow()
        ex = await _execution(self.user, shadow)
        await self.call(ex, {"tasks": [{"title": "a", "status": "done"}]})
        before = len(shadow.events)
        body = self.body(await self.call(ex, {}))
        self.assertEqual((body["changed"], [t["title"] for t in body["tasks"]]), (False, ["a"]))
        self.assertEqual(len(shadow.events), before)

    async def test_a_bad_list_gives_the_model_a_reason_and_keeps_the_old_list(self):
        shadow = FakeShadow()
        ex = await _execution(self.user, shadow)
        await self.call(ex, {"tasks": [{"title": "keep me"}]})
        body = self.body(await self.call(ex, {"tasks": [{"title": "a", "status": "in_progress"}, {"title": "b", "status": "in_progress"}]}))
        self.assertIn("Only one", body["error"])
        self.assertEqual([t["title"] for t in body["tasks"]], ["keep me"])
        self.assertEqual(len(shadow.events), 1)

    async def test_a_subagent_that_shares_the_execution_keeps_its_own_list(self):
        shadow = FakeShadow()
        ex = await _execution(self.user, shadow)
        await self.call(ex, {"tasks": [{"title": "main"}]})
        ex.caller_agent_name = "researcher"
        await self.call(ex, {"tasks": [{"title": "sub"}]})
        self.assertEqual([e["agent"] for e in shadow.events], ["orchestrator", "researcher"])
        ex.caller_agent_name = "orchestrator"
        self.assertEqual(self.body(await self.call(ex, {}))["tasks"][0]["title"], "main")

    async def test_the_result_is_labelled_like_any_tool_result(self):
        from core.security import provenance
        self.assertTrue(provenance.origin_for_tool("task_list"))

    def test_the_tool_is_read_only_and_declares_nothing_to_undo(self):
        from core.tools.base import ToolAuthority
        from tools.default.task_tools import TaskListTool
        self.assertEqual(TaskListTool.authority, ToolAuthority.READ_ONLY)
        self.assertEqual(TaskListTool.effects, ())


# ---------------------------------------------------------------------------------------------------------------------
# 5. plan mode, the stream buffer, the trace
# ---------------------------------------------------------------------------------------------------------------------

class TestWhereItAppears(unittest.IsolatedAsyncioTestCase):

    def test_plan_mode_has_no_checklist_tool_and_the_other_modes_do(self):
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        for mode, expected in (("plan_execute", False), ("conversational", True), ("", True)):
            with self.subTest(mode):
                reg = UserToolRegistry(default_tools=True, execution_mode=mode, progressive=False)
                self.assertEqual("task_list" in reg.all_tools(), expected)

    def test_in_plan_mode_the_tool_cannot_be_promoted_either(self):
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        plan = UserToolRegistry(default_tools=True, execution_mode="plan_execute", progressive=True)
        chat = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=True)
        self.assertFalse(plan.promote("task_list"))
        self.assertTrue(chat.promote("task_list"))

    def test_adding_a_category_in_plan_mode_does_not_bring_the_tool_back(self):
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        plan = UserToolRegistry(default_tools=True, execution_mode="plan_execute", progressive=True, allowed_categories={"filesystem"})
        chat = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=True, allowed_categories={"filesystem"})
        self.assertNotIn("task_list", plan.add_category("general"))
        self.assertIn("task_list", chat.add_category("general"))

    async def test_the_stream_buffer_forwards_the_event(self):
        from core.stream_buffer import BufferedStream

        async def source():
            yield TasksChunk(agent="orchestrator", tasks=[{"id": 1, "title": "a", "status": "done"}], source="plan")

        got = [c async for c in BufferedStream(source()).stream_and_buffer()]
        self.assertEqual(len(got), 1)
        self.assertIsInstance(got[0], TasksChunk)

    async def test_the_trace_replays_the_event_with_the_whole_list(self):
        import api.executions as ex_api
        from core.broker import local_broker as _broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        shadow = LocalShadowBuffer()
        await shadow.append(T.payload("orchestrator", [{"id": 1, "title": "a", "status": "done"}, {"id": 2, "title": "b", "status": "pending"}]))
        await shadow.append(T.payload("orchestrator", [{"id": 1, "title": "a", "status": "done"}, {"id": 2, "title": "b", "status": "not_finished"}], final=True))
        with patch.object(_broker, "get_shadow_buffer", return_value=shadow):
            steps = await ex_api._trace_from_shadow_buffer("any")
        self.assertEqual([s.type for s in steps], ["tasks", "tasks"])
        self.assertEqual((steps[1].content["final"], steps[1].content["agent"], steps[1].content["source"]), (True, "orchestrator", "tool"))
        self.assertEqual([t["status"] for t in steps[1].content["tasks"]], ["done", "not_finished"])


# ---------------------------------------------------------------------------------------------------------------------
# 6. the real runner, and a background subagent
# ---------------------------------------------------------------------------------------------------------------------

class TestTheRunEnds(unittest.IsolatedAsyncioTestCase):

    async def run_with(self, agent_calls, cancel=False):
        import core.execution.runner as mod
        from core.broker import local_broker as _broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        from core.execution.models import ConversationExecution, ExecutionStatus
        execution = ConversationExecution(execution_id=_uid("ex"), conversation_id=_uid("conv"), user_id="user-1", session_id="s",
                                          status=ExecutionStatus.PENDING, buffer=None)

        class Agent:
            async def call(self, messages, stream=True):
                from core.types import TextChunk
                yield TextChunk(content="working")
                await agent_calls(execution)
                yield TextChunk(content="done")

        shadow = LocalShadowBuffer()
        blackboard = MagicMock()
        blackboard.delete = AsyncMock()
        reg = mod.redis_execution_registry
        with patch.object(reg, "mark_execution_running", new=AsyncMock()), patch.object(reg, "update_execution", new=AsyncMock()), \
             patch.object(reg, "heartbeat", new=AsyncMock()), patch.object(reg, "connect", new=AsyncMock()), \
             patch.object(reg, "mark_execution_finished", new=AsyncMock()), patch.object(reg, "mark_execution_cancelled", new=AsyncMock()), \
             patch.object(_broker, "get_shadow_buffer", return_value=shadow), patch.object(mod, "ExecutionBlackboard", return_value=blackboard), \
             patch.object(mod.ExecutionStateMachine, "assert_transition_allowed"), patch.object(mod.event_bus, "publish"):
            await mod.run_execution(execution=execution, agent=Agent(), messages=[{"role": "user", "content": "go"}], finalizer=AsyncMock())
        return execution, [c for c in shadow.chunks_from(0) if str(getattr(c.get("type"), "value", c.get("type"))) == "tasks"]

    async def test_a_finished_run_closes_the_open_items_and_says_so_last(self):
        async def work(ex):
            await set_list(ex, [{"title": "a", "status": "done"}, {"title": "b", "status": "in_progress"}, {"title": "c"}])
        execution, events = await self.run_with(work)
        self.assertEqual(len(events), 2)
        self.assertFalse(events[0]["final"])
        self.assertTrue(events[1]["final"])
        self.assertEqual([t["status"] for t in events[1]["tasks"]], ["done", "not_finished", "not_finished"])

    async def test_a_run_whose_list_is_all_done_gets_no_extra_event(self):
        async def work(ex):
            await set_list(ex, [{"title": "a", "status": "done"}])
        _, events = await self.run_with(work)
        self.assertEqual(len(events), 1)

    async def test_a_run_that_paused_for_a_wakeup_keeps_its_open_items(self):
        from core.execution.models import ExecutionStatus

        async def work(ex):
            await set_list(ex, [{"title": "a", "status": "in_progress"}])
            ex.status = ExecutionStatus.AWAITING_WAKEUP
        _, events = await self.run_with(work)
        self.assertEqual(len(events), 1)
        self.assertFalse(events[0]["final"])


class TestBackgroundSubagent(unittest.IsolatedAsyncioTestCase):

    async def test_its_list_reaches_the_parents_stream_under_its_own_name_and_is_closed_at_its_end(self):
        from config.settings import set_user_session
        from tools.default.delegate_tool import DelegateToAgentTool
        user = _uid("u")
        set_user_session(user, provider="openai", model="gpt-x")
        shadow = FakeShadow()
        parent = await _execution(user, shadow)

        async def fake_run(self_, **kw):
            child = kw["child_execution"]
            self.assertIs(child.shadow, shadow)
            child.caller_agent_name = "researcher"                   # what the real _run_and_finalize sets while the child runs
            await set_list(child, [{"title": "look", "status": "in_progress"}])

        plan = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])
        tool = DelegateToAgentTool()
        tool.execution = parent
        import asyncio
        with patch("core.providers.usability.resolve_child_target", return_value=plan), patch("core.agent_engine.AgentEngine", MagicMock()), \
             patch.object(DelegateToAgentTool, "_run_and_finalize", new=fake_run), \
             patch.object(DelegateToAgentTool, "_finalize_background_execution", new=AsyncMock()):
            await tool.run({"agent_name": "researcher", "task": "look it up", "background": True})
            for t in [t for t in asyncio.all_tasks() if (t.get_name() or "").startswith("subagent-bg-")]:
                await t
        events = [e for e in shadow.events if e["type"] == "tasks"]
        self.assertEqual([(e["agent"], e["final"]) for e in events], [("researcher", False), ("researcher", True)])
        self.assertEqual(events[-1]["tasks"][0]["status"], "not_finished")


# ---------------------------------------------------------------------------------------------------------------------
# 7. which delegation an event belongs to (parent_call_id), and a stream for plan runs
# ---------------------------------------------------------------------------------------------------------------------

class TestParentCallId(unittest.IsolatedAsyncioTestCase):

    async def test_a_subagent_list_is_keyed_by_agent_and_delegating_call(self):
        shadow = FakeShadow()
        ex = run_of(shadow, agent="researcher")
        ex.caller_call_id = "call-A"
        await set_list(ex, [{"title": "first"}])
        ex.caller_call_id = "call-B"                                              # a second delegation to the same agent
        await set_list(ex, [{"title": "second one"}, {"title": "second two"}])
        self.assertEqual([(e["agent"], e["parent_call_id"], len(e["tasks"])) for e in shadow.events],
                         [("researcher", "call-A", 1), ("researcher", "call-B", 2)])
        self.assertEqual([t["title"] for t in T.current(ex)], ["second one", "second two"])
        self.assertEqual([t["title"] for t in T.current(ex, "researcher", "call-A")], ["first"])
        self.assertEqual(T.current(ex, "researcher", None), [])                  # the main agent has no list under that name

    async def test_the_main_agents_list_has_no_parent_call(self):
        shadow = FakeShadow()
        await set_list(run_of(shadow), [{"title": "a"}])
        self.assertIsNone(shadow.events[0]["parent_call_id"])

    async def test_the_end_of_a_run_closes_each_delegations_list_with_its_own_id(self):
        shadow = FakeShadow()
        ex = run_of(shadow, agent="researcher")
        for call in ("call-A", "call-B"):
            ex.caller_call_id = call
            await set_list(ex, [{"title": "x", "status": "in_progress"}])
        before = len(shadow.events)
        await close_open_lists(ex)
        final = shadow.events[before:]
        self.assertEqual(sorted((e["parent_call_id"], e["final"]) for e in final), [("call-A", True), ("call-B", True)])

    async def test_the_chunk_and_the_trace_carry_the_field(self):
        self.assertEqual(TasksChunk(agent="a", parent_call_id="c").parent_call_id, "c")
        self.assertEqual(set(T.payload("a", [])), set(TasksChunk().__dict__))
        import api.executions as ex_api
        from core.broker import local_broker as _broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        shadow = LocalShadowBuffer()
        await shadow.append(T.payload("researcher", [{"id": 1, "title": "a", "status": "done"}], parent_call_id="call-A"))
        with patch.object(_broker, "get_shadow_buffer", return_value=shadow):
            steps = await ex_api._trace_from_shadow_buffer("any")
        self.assertEqual(steps[0].content["parent_call_id"], "call-A")

    async def test_the_dispatcher_gives_a_tool_the_id_of_its_call(self):
        from config.settings import set_user_session
        from core.tools.base import ToolResult
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        from tools.default.task_tools import TaskListTool
        load_all_tools()
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        user = _uid("u")
        set_user_session(user, provider="openai", model="gpt-x")
        ex = await _execution(user, FakeShadow())
        seen = {}

        async def run(self_, args):
            seen["call_id"] = getattr(self_, "call_id", None)
            return ToolResult(result={})
        with patch.object(TaskListTool, "run", new=run):
            await ToolDispatcher.execute_tool(call_id="call-xyz", tool_name="task_list", arguments={}, tool_classes=reg.all_tools(),
                                              execution_metadata={"execution": ex})
        self.assertEqual(seen["call_id"], "call-xyz")


class TestDelegationTagging(unittest.IsolatedAsyncioTestCase):
    """The real delegate_to_agent tool with a fake child engine: every `subagent` event and the child's checklist carry the call's id."""

    async def delegate(self, call_id, agent="researcher", parent=None, shadow=None, work=None):
        from config.settings import set_user_session
        from tools.default.delegate_tool import DelegateToAgentTool
        user = _uid("u")
        set_user_session(user, provider="openai", model="gpt-x")
        shadow = shadow or FakeShadow()
        parent = parent or await _execution(user, shadow)

        class FakeEngine:
            def __init__(self, **kw):
                self.execution = kw["execution"]

            async def call(self, messages, stream=True):
                if work:
                    await work(self.execution)
                yield SimpleNamespace(type="text", content="found it")
                yield SimpleNamespace(type="tool_call", tool_name="web_search", arguments={})

        plan = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])
        tool = DelegateToAgentTool()
        tool.execution = parent
        if call_id:
            tool.call_id = call_id
        with patch("core.providers.usability.resolve_child_target", return_value=plan), patch("core.agent_engine.AgentEngine", FakeEngine):
            await tool.run({"agent_name": agent, "task": "look it up"})
        return parent, shadow

    async def test_every_subagent_event_carries_the_delegating_calls_id(self):
        _, shadow = await self.delegate("call-777")
        events = [e for e in shadow.events if e["type"] == "subagent"]
        self.assertEqual([e["event"] for e in events], ["started", "text", "tool_call", "completed"])
        self.assertEqual({e["parent_call_id"] for e in events}, {"call-777"})

    async def test_without_a_call_id_the_events_fall_back_to_the_runs_id(self):
        parent, shadow = await self.delegate(None)
        self.assertEqual({e["parent_call_id"] for e in shadow.events if e["type"] == "subagent"}, {parent.execution_id})

    async def test_the_subagents_checklist_is_tagged_with_the_call_and_the_marker_is_given_back(self):
        async def work(child):
            await set_list(child, [{"title": "look", "status": "in_progress"}])
        parent, shadow = await self.delegate("call-777", work=work)
        mine = [e for e in shadow.events if e["type"] == "tasks"]
        self.assertEqual([(e["agent"], e["parent_call_id"], e["final"]) for e in mine], [("researcher", "call-777", False)])
        self.assertIsNone(getattr(parent, "caller_call_id", None))               # the parent's own lists are back to "no delegating call"
        self.assertEqual(parent.caller_agent_name, "orchestrator")

    async def test_two_delegations_to_the_same_agent_keep_separate_lists(self):
        async def work_a(child):
            await set_list(child, [{"title": "A work", "status": "in_progress"}])

        async def work_b(child):
            await set_list(child, [{"title": "B work 1"}, {"title": "B work 2"}])
        parent, shadow = await self.delegate("call-A", work=work_a)
        await self.delegate("call-B", parent=parent, shadow=shadow, work=work_b)
        lists = {k: [t["title"] for t in v] for k, v in parent.task_lists.items()}
        self.assertEqual(lists, {("researcher", "call-A"): ["A work"], ("researcher", "call-B"): ["B work 1", "B work 2"]})


class TestParallelDelegation(unittest.IsolatedAsyncioTestCase):

    def test_a_childs_view_has_its_own_call_marker_and_leaves_the_real_execution_alone(self):
        from tools.default.parallel_delegate_tool import _ExecutionView
        real = SimpleNamespace(caller_agent_name="orchestrator", task_lists={}, shadow=None)
        a, b = _ExecutionView(real, "researcher", "call-1#0"), _ExecutionView(real, "researcher", "call-1#1")
        self.assertEqual((a.caller_call_id, b.caller_call_id), ("call-1#0", "call-1#1"))
        self.assertIsNone(getattr(real, "caller_call_id", None))
        self.assertIs(a.task_lists, real.task_lists)                              # the lists are shared; the keys tell them apart

    async def test_two_children_with_the_same_name_keep_separate_lists_through_their_views(self):
        from tools.default.parallel_delegate_tool import _ExecutionView
        shadow = FakeShadow()
        real = run_of(shadow)
        a, b = _ExecutionView(real, "researcher", "call-1#0"), _ExecutionView(real, "researcher", "call-1#1")
        await set_list(a, [{"title": "A"}])
        await set_list(b, [{"title": "B"}])
        self.assertEqual(sorted((e["parent_call_id"], e["tasks"][0]["title"]) for e in shadow.events), [("call-1#0", "A"), ("call-1#1", "B")])

    async def test_the_real_tool_gives_each_child_its_own_delegation_id(self):
        from config.settings import set_user_session
        from tools.default import parallel_delegate_tool as pd
        user = _uid("u")
        set_user_session(user, provider="openai", model="gpt-x")
        parent = await _execution(user, FakeShadow())
        seen = []

        async def fake_run_one(*, task, view, **kw):
            seen.append((task.agent_name, view.caller_call_id))
            return {"agent_name": task.agent_name, "status": "completed", "result": "ok", "duration_ms": 1}
        tool = pd.ParallelDelegateTool()
        tool.execution = parent
        tool.call_id = "call-9"
        with patch.object(pd, "_run_one", fake_run_one):
            await tool.run({"tasks": [{"agent_name": "researcher", "task": "x"}, {"agent_name": "researcher", "task": "y"}, {"agent_name": "writer", "task": "z"}]})
        self.assertEqual(sorted(seen), [("researcher", "call-9#0"), ("researcher", "call-9#1"), ("writer", "call-9#2")])

    async def test_the_real_child_runner_tags_its_events(self):
        from tools.default import parallel_delegate_tool as pd
        shadow = FakeShadow()
        real = SimpleNamespace(execution_id="ex-1", shadow=shadow, blackboard=None, cancel_token=None, user_registry=None, session_id="s")
        view = pd._ExecutionView(real, "researcher", "call-5#0")
        plan = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])

        class FakeEngine:
            def __init__(self, **kw):
                pass

            async def call(self, messages, stream=True):
                yield SimpleNamespace(type="text", content="hi")
        task = SimpleNamespace(agent_name="researcher", task="x", context=None)
        cfg = SimpleNamespace(max_steps=2, tools=[], system_prompt="s", provider=None, model=None)
        with patch("core.providers.usability.resolve_child_target", return_value=plan), patch("core.agent_engine.AgentEngine", FakeEngine):
            await pd._run_one(task=task, view=view, cfg=cfg, provider="openai", model="gpt-x", api_key="", write_to_blackboard=False)
        events = [e for e in shadow.events if e["type"] == "subagent"]
        self.assertTrue(events)
        self.assertEqual({e["parent_call_id"] for e in events}, {"call-5#0"})


class TestPlanRunHasAStream(unittest.IsolatedAsyncioTestCase):

    async def test_the_plan_runner_hands_the_runs_stream_to_tools(self):
        import core.execution.pev_runner as mod
        from core.broker import local_broker as _broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        from core.execution.models import ConversationExecution, ExecutionStatus
        from core.types import StepProgressChunk, TextChunk
        execution = ConversationExecution(execution_id=_uid("ex"), conversation_id=_uid("conv"), user_id="user-1", session_id="s",
                                          status=ExecutionStatus.PENDING, buffer=None)
        seen = {}
        shadow = LocalShadowBuffer()

        async def fake_pev_stream(**kw):
            seen["shadow"] = getattr(execution, "shadow", None)
            await set_list(execution, [{"title": "from a tool in a plan run"}])      # what a delegated subagent's tool would do
            yield TextChunk(content="x")
            execution.cancel_token.cancelled = True
            yield StepProgressChunk(step_status="cancelled", goal="g")
        reg = mod.redis_execution_registry
        with patch.object(mod, "_pev_stream", new=fake_pev_stream), patch.object(mod, "get_user_session", return_value={"require_plan_approval": False}), \
             patch.object(reg, "mark_execution_planning", new=AsyncMock()), patch.object(reg, "update_execution", new=AsyncMock()), \
             patch.object(reg, "mark_execution_running", new=AsyncMock()), patch.object(reg, "heartbeat", new=AsyncMock()), \
             patch.object(reg, "connect", new=AsyncMock()), patch.object(reg, "mark_execution_cancelled", new=AsyncMock()), \
             patch.object(_broker, "get_shadow_buffer", return_value=shadow), patch.object(mod.ExecutionStateMachine, "assert_transition_allowed"), \
             patch.object(mod.event_bus, "publish"):
            await mod.run_pev_execution(execution=execution, agent=MagicMock(), messages=[{"role": "user", "content": "go"}], finalizer=AsyncMock())
        self.assertIs(seen["shadow"], shadow)


if __name__ == "__main__":
    unittest.main()
