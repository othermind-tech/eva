"""
A stop by the user overrides the request that asked for the work (2026-12-02).

Found live: after a user stopped a delegation, the work was started again every time. What this covers:

  1. the run's list of stops and the words built from it (core/progress/user_stops.py, prompts/user_stops.py)
  2. the delegation tools: the result the delegating model reads, the user's reason on the record and the row, background and parallel children
  3. the dispatcher: after a stop, a call that starts a subagent asks the user; yes and no are remembered; no run is cancelled; no auto-retry
  4. the approval gate: refusing scope "delegation" leaves the run running; other scopes are unchanged
  5. the stop call's optional reason
  6. a plan run: the later steps, the step checker, the re-planner and the closing check are told
"""
from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.execution.models import ExecutionStatus
from core.progress import delegation as dg
from core.progress import user_stops as us
from core.record.backend import StreamRef
from core.tools.base import ToolResult
from core.types import TextChunk, ToolErrorType, ToolExecutionStatus
from prompts import user_stops as words
from test_delegation_control_unit import Base, FakeShadow, _uid, make_execution, until, write_lane


def stopped(reason=None, agent="cleaner", task="delete the tmp files"):
    ledger = us.UserStops()
    ledger.add(key="lane-1", agent_name=agent, task=task, reason=reason)
    return ledger


# ---------------------------------------------------------------------------------------------------------------------
# 1. the list of stops and the words
# ---------------------------------------------------------------------------------------------------------------------

class TestTheList(unittest.TestCase):

    def test_a_reason_is_one_line_cut_to_length_and_none_when_empty(self):
        self.assertEqual(us.clean_reason("  wrong\n\n folder\t "), "wrong folder")
        self.assertIsNone(us.clean_reason("   \n "))
        self.assertIsNone(us.clean_reason(None))
        self.assertEqual(len(us.clean_reason("x" * 900)), us.MAX_REASON_CHARS)

    def test_the_same_delegation_noted_twice_is_one_stop_and_keeps_the_reason(self):
        ledger = us.UserStops()
        ledger.add(key="a", agent_name="x", task="t" * 500)
        ledger.add(key="a", agent_name="x", reason="because")
        ledger.add(key="a", agent_name="x")                                       # no reason this time: the old one stays
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger.get("a").reason, "because")
        self.assertEqual(len(ledger.get("a").task), us.MAX_TASK_CHARS)
        self.assertIsNone(ledger.get("b"))
        self.assertIsNone(ledger.get(None))

    def test_a_new_stop_of_an_agent_takes_back_an_earlier_yes_but_not_the_same_stop_noted_again(self):
        ledger = us.UserStops()
        ledger.add(key="a", agent_name="x")
        ledger.allowed.add("x")
        ledger.add(key="a", agent_name="x", reason="late reason")
        self.assertIn("x", ledger.allowed)
        ledger.add(key="b", agent_name="x")
        self.assertNotIn("x", ledger.allowed)

    def test_a_run_has_one_list_made_on_first_use_and_shared_with_a_background_child(self):
        parent, child = SimpleNamespace(), SimpleNamespace()
        self.assertIsNone(us.of(parent))
        self.assertEqual(us.count(parent), 0)
        us.share(parent, child)
        self.assertIsNotNone(us.of(parent))
        self.assertIs(us.of(child), us.of(parent))
        us.of(child).add(key="k", agent_name="x")
        self.assertEqual((us.count(parent), us.count(child)), (1, 1))
        self.assertIs(us.ledger(parent), us.of(parent))
        self.assertIsNone(us.ledger(None))
        self.assertIsNone(us.of(MagicMock()))                                     # a made-up attribute is not a list of stops

    def test_the_agents_a_call_would_start(self):
        self.assertEqual(us.names_in_call("delegate_to_agent", {"agent_name": "a", "task": "t"}), {"a"})
        self.assertEqual(us.names_in_call("parallel_delegate", {"tasks": [{"agent_name": "a"}, {"agent_name": "b"}, {"agent_name": "a"}]}), {"a", "b"})
        self.assertEqual(us.names_in_call("coordinate", {"goal": "g"}), {"coordinate"})
        self.assertEqual(us.names_in_call("coordinate", None), {"coordinate"})

    def test_the_question_names_what_was_stopped_the_reason_and_that_no_does_not_stop_the_run(self):
        ledger = stopped(reason="it was deleting the wrong files")
        ledger.add(key="lane-2", agent_name="reader")
        text = us.question(ledger)
        for part in ("'cleaner'", "it was deleting the wrong files", "'reader'", "does not stop the run"):
            self.assertIn(part, text)

    def test_every_refusal_says_not_to_try_again(self):
        for why in ("said_no", "no_answer", "refused", "unanswered", "daemon"):
            text = us.refusal("delegate_to_agent", why)
            self.assertIn("was not run", text)
            self.assertIn("Do not try again", text)


class TestTheWords(unittest.TestCase):

    def test_with_no_reason_the_model_is_told_not_to_redo_it_by_any_route_and_to_ask(self):
        text = words.result_instruction(None)
        for part in ("overrides the earlier request", "Do not run it again", "another route", "ask the user"):
            self.assertIn(part, text)

    def test_with_a_reason_the_model_is_told_to_follow_it(self):
        text = words.result_instruction("use the staging folder")
        self.assertIn('Their reason: "use the staging folder"', text)
        self.assertIn("do it that way and no other", text)
        self.assertIn("overrides the earlier request", text)

    def test_each_kind_of_prompt_gets_the_stops_and_its_own_rule(self):
        ledger = stopped(reason="wrong folder")
        blocks = {a: words.block(ledger, a) for a in ("step", "verifier", "replan", "plan_verifier")}
        for audience, text in blocks.items():
            self.assertIn("## Stopped by the user in this run", text, audience)
            self.assertIn("it is not a further attempt", text, audience)
            for part in ("'cleaner'", "delete the tmp files", "wrong folder"):
                self.assertIn(part, text, audience)
        self.assertEqual(len(set(blocks.values())), 4)
        self.assertIn("not a failure to work around", blocks["replan"])
        self.assertIn("Do not include any step that does the stopped work again", blocks["replan"])
        self.assertIn("plan no step that needs their reply", blocks["replan"])
        self.assertIn("Do not do that work again", blocks["step"])
        self.assertIn("Judge honestly", blocks["verifier"])
        self.assertIn("the user stopped", blocks["plan_verifier"])

    def test_a_stop_the_user_has_since_allowed_again_is_left_out(self):
        ledger = stopped()
        ledger.add(key="lane-2", agent_name="reader")
        ledger.allowed.add("cleaner")
        text = words.block(ledger, "step")
        self.assertNotIn("'cleaner'", text)
        self.assertIn("'reader'", text)
        ledger.allowed.add("reader")
        self.assertEqual(words.block(ledger, "replan"), "")
        ledger.add(key="lane-3", agent_name="cleaner")                     # stopped again: it counts again
        self.assertIn("'cleaner'", words.block(ledger, "step"))

    def test_nothing_stopped_means_nothing_added(self):
        self.assertEqual(words.block(None, "step"), "")
        self.assertEqual(words.block(us.UserStops(), "replan"), "")


# ---------------------------------------------------------------------------------------------------------------------
# 2. the delegation tools
# ---------------------------------------------------------------------------------------------------------------------

class TestTheDelegationTools(Base):

    async def stop(self, parent, reason=None):
        lane_id = next(iter(await self.running(parent)))
        self.assertTrue(await until(self.gate.said.is_set))
        dg.request_cancel(parent.user_id, parent.conversation_id, lane_id, reason=reason)
        return lane_id

    async def test_the_stop_and_its_reason_are_known_to_the_run_at_once(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        lane_id = await self.stop(parent, reason="wrong folder")
        ledger = us.of(parent)                                     # before the delegation has ended
        self.assertEqual([(s.key, s.agent_name, s.task, s.reason) for s in ledger.items], [(lane_id, "scribe", "look it up", "wrong folder")])
        await asyncio.wait_for(task, 5)
        self.assertEqual(len(us.of(parent)), 1)

    async def test_the_result_tells_the_delegating_model_the_reason_and_what_to_do(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        await self.stop(parent, reason="wrong folder")
        result = (await asyncio.wait_for(task, 5)).result
        self.assertEqual(result["user_reason"], "wrong folder")
        self.assertEqual(result["instruction"], words.result_instruction("wrong folder"))
        rows = await self.settled_rows(parent, "cancelled")
        self.assertEqual(rows[0]["stop_reason"], "wrong folder")

    async def test_without_a_reason_there_is_an_instruction_and_no_reason(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        await self.stop(parent)
        result = (await asyncio.wait_for(task, 5)).result
        self.assertEqual(result["instruction"], words.result_instruction(None))
        self.assertNotIn("user_reason", result)
        self.assertIsNone((await self.settled_rows(parent, "cancelled"))[0]["stop_reason"])

    async def test_a_delegation_that_finishes_carries_no_instruction_and_notes_no_stop(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        await self.running(parent)
        self.gate.event.set()
        result = (await asyncio.wait_for(task, 5)).result
        self.assertNotIn("instruction", result)
        self.assertEqual(us.count(parent), 0)

    async def test_stopping_the_whole_run_is_not_a_stop_of_one_delegation(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        task = await self.start(parent)
        await self.running(parent)
        parent.cancel_token.cancelled = True
        result = (await asyncio.wait_for(task, 5)).result
        self.assertNotIn("instruction", result)
        self.assertEqual(us.count(parent), 0)

    async def test_stopping_a_background_delegation_is_noted_on_the_parent_run(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        with patch("core.events_publisher.publish_user_event", new=AsyncMock()):
            result = (await asyncio.wait_for(await self.start(parent, args={"background": True}), 5)).result
            self.assertEqual(result["status"], "started_in_background")
            await self.stop(parent, reason="no longer needed")
            self.assertEqual([s.reason for s in us.of(parent).items], ["no longer needed"])
            self.assertIs(us.of(self.gate.engines[0].execution), us.of(parent))     # what it starts itself is held to the same stops
            rows = await self.settled_rows(parent, "cancelled")
        self.assertEqual(rows[0]["stop_reason"], "no longer needed")

    async def test_cancelling_a_background_delegations_own_execution_counts_as_the_same_stop(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        with patch("core.events_publisher.publish_user_event", new=AsyncMock()):
            await asyncio.wait_for(await self.start(parent, args={"background": True}), 5)
            await self.running(parent)
            self.assertTrue(await until(self.gate.said.is_set))
            self.gate.engines[0].execution.cancel_token.cancelled = True              # what POST /executions/{id}/cancel does
            await self.settled_rows(parent, "cancelled")
            self.assertTrue(await until(lambda: us.count(parent) == 1))
        self.assertEqual(us.of(parent).items[0].agent_name, "scribe")

    async def child(self, parent, name, call_id):
        from tools.default import parallel_delegate_tool as pd
        view = pd._ExecutionView(parent, name, call_id)
        task = SimpleNamespace(agent_name=name, task=f"work of {name}", context=None)
        cfg = SimpleNamespace(max_steps=2, tools=[], system_prompt="s", provider=None, model=None, description=None)
        return asyncio.create_task(pd._run_one(task=task, view=view, cfg=cfg, provider="openai", model="gpt-x", api_key="", write_to_blackboard=False))

    async def test_only_the_stopped_parallel_child_carries_the_instruction(self):
        parent = await make_execution(_uid("u"), FakeShadow())
        a, b = await self.child(parent, "alpha", "call-9#0"), await self.child(parent, "beta", "call-9#1")
        lanes = await self.running(parent, 2)
        await until(self.gate.said.is_set)
        lane_a = next(lane for lane, live in lanes.items() if live.agent_name == "alpha")
        dg.request_cancel(parent.user_id, parent.conversation_id, lane_a, reason="too slow")
        first = await asyncio.wait_for(a, 5)
        self.gate.event.set()
        second = await asyncio.wait_for(b, 5)
        self.assertEqual((first["user_reason"], first["instruction"]), ("too slow", words.result_instruction("too slow")))
        self.assertNotIn("instruction", second)
        self.assertEqual([(s.agent_name, s.task) for s in us.of(parent).items], [("alpha", "work of alpha")])
        rows = {r["agent_name"]: r["stop_reason"] for r in await self.settled_rows(parent, "cancelled")}
        self.assertEqual(rows, {"alpha": "too slow", "beta": None})


class TestCoordinate(unittest.IsolatedAsyncioTestCase):

    async def test_the_synthesis_and_the_result_say_the_user_stopped_it(self):
        from tools.default.coordinate_tool import CoordinateTool
        plan = json.dumps({"goal_summary": "g", "synthesis_instruction": "combine",
                           "phases": [{"phase": 1, "execution": "parallel", "tasks": [{"agent_name": "helper", "task": "t"}]}]})
        llm = AsyncMock(side_effect=[plan, "synthesised"])
        child = AsyncMock(return_value={"agent_name": "helper", "status": "cancelled", "error": "Stopped by the user before it finished.",
                                        "instruction": words.result_instruction(None)})
        cfg = SimpleNamespace(name="helper", description="d", system_prompt="s", tools=[], max_steps=3, model=None, provider=None)
        tool = CoordinateTool()
        tool.execution = SimpleNamespace(user_id="u", execution_id="e", conversation_id="c", shadow=None, blackboard=None,
                                         cancel_token=SimpleNamespace(cancelled=False), delegation_depth=0, parent_project_id=None)
        with patch("config.settings.get_user_session", return_value={"provider": "groq", "model": "m", "api_key": "k"}), \
             patch("core.agents.registry.subagent_registry.get", new=AsyncMock(return_value=cfg)), \
             patch("core.agents.registry.subagent_registry.list", new=AsyncMock(return_value=[cfg])), \
             patch("core.providers.fallback_call.call_with_full_fallback", new=llm), \
             patch("tools.default.coordinate_tool._run_one", new=child):
            result = (await tool.run({"goal": "g", "strategy": "adaptive"})).result
        self.assertEqual(result["instruction"], words.result_instruction(None))
        asked = json.dumps([[str(a) for a in c.args] + [str(v) for v in c.kwargs.values()] for c in llm.await_args_list])
        self.assertIn("(stopped by the user)", asked)
        self.assertNotIn("**helper** (failed)", asked)


# ---------------------------------------------------------------------------------------------------------------------
# 3. the dispatcher
# ---------------------------------------------------------------------------------------------------------------------

def registry():
    from core.tools.loader import load_all_tools
    from core.tools.user_registry import UserToolRegistry
    load_all_tools()
    return UserToolRegistry(default_tools=True, execution_mode="plan_execute", progressive=False)


ONE = {"agent_name": "cleaner", "task": "delete the tmp files"}
OTHER = {"agent_name": "reader", "task": "read the notes"}


class DispatchCase(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from config.settings import ToolApprovalMode, set_user_session
        self.user = _uid("u")
        set_user_session(self.user, provider="openai", model="gpt-x", tool_approval_mode=ToolApprovalMode.AUTO.value)
        self.reg = registry()
        self.ex = await make_execution(self.user, running=True)
        self.prompts = AsyncMock(return_value=True)
        self.runs = {name: AsyncMock(return_value=ToolResult(result="done"))
                     for name in ("delegate_to_agent", "parallel_delegate", "coordinate")}
        # Patched once for the whole test: calls that overlap must not each patch and unpatch (that leaves the fake behind).
        for target, replacement in (
            ("core.tools.dispatcher.gate_approval", self._ask),
            ("tools.default.delegate_tool.DelegateToAgentTool.run", self._runner("delegate_to_agent")),
            ("tools.default.parallel_delegate_tool.ParallelDelegateTool.run", self._runner("parallel_delegate")),
            ("tools.default.coordinate_tool.CoordinateTool.run", self._runner("coordinate")),
        ):
            patcher = patch(target, new=replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def _ask(self, **kw):
        return await self.prompts(**kw)

    def _runner(self, name):
        case = self

        async def run(tool_self, args):
            made = case.runs[name]
            if isinstance(made, AsyncMock):
                return await made(args)
            return await made(tool_self, args)

        return run

    def stop(self, agent="cleaner", key="lane-1", reason=None, ex=None):
        us.ledger(ex or self.ex).add(key=key, agent_name=agent, task="t", reason=reason)

    async def call(self, name="delegate_to_agent", arguments=ONE, ex=None):
        from core.tools.dispatcher import ToolDispatcher
        return await ToolDispatcher.execute_tool(call_id=_uid("call"), tool_name=name, arguments=dict(arguments),
                                                 tool_classes=self.reg.all_tools(), execution_metadata={"execution": ex or self.ex})


class TestTheGate(DispatchCase):

    async def test_before_any_stop_nothing_is_asked(self):
        for _ in range(2):
            self.assertEqual((await self.call()).status, ToolExecutionStatus.SUCCESS)
        us.ledger(self.ex)                                                     # a list with nothing on it asks nothing either
        await self.call()
        self.prompts.assert_not_awaited()

    async def test_after_a_stop_the_user_is_asked_even_when_the_mode_never_asks(self):
        self.stop(reason="wrong folder")
        result = await self.call()
        self.assertEqual(result.status, ToolExecutionStatus.SUCCESS)
        kw = self.prompts.await_args.kwargs
        self.assertEqual((kw["scope"], kw["tool_name"], kw["authority"]), ("delegation", "delegate_to_agent", "mutating"))
        self.assertIn("'cleaner'", kw["note"])
        self.assertIn("wrong folder", kw["note"])
        self.assertEqual(kw["arguments"]["task"], "delete the tmp files")
        self.assertGreaterEqual(kw["preview_max_len"], 1000)                    # the task is what is being approved
        self.runs["delegate_to_agent"].assert_awaited_once()

    async def test_every_delegating_tool_is_asked_about_and_other_tools_are_not(self):
        from core.tools.dispatcher import ToolDispatcher
        flagged = {n for n, cls in self.reg.all_tools().items() if getattr(cls, "starts_subagents", False)}
        self.assertEqual(flagged, {"delegate_to_agent", "parallel_delegate", "coordinate"})
        self.stop()
        self.prompts.return_value = False
        for name, args in (("parallel_delegate", {"tasks": [{"agent_name": "x", "task": "t"}]}), ("coordinate", {"goal": "g"})):
            self.assertEqual((await self.call(name, args)).status, ToolExecutionStatus.FAILURE, name)
            self.runs[name].assert_not_awaited()
        self.assertEqual(self.prompts.await_count, 2)
        listing = self.reg.all_tools()["list_files"]
        ran = AsyncMock(return_value=ToolResult(result="ok"))
        with patch.object(listing, "run", new=ran):
            await ToolDispatcher.execute_tool(call_id="c-ls", tool_name="list_files", arguments={"path": "."},
                                              tool_classes=self.reg.all_tools(), execution_metadata={"execution": self.ex})
        ran.assert_awaited_once()
        self.assertEqual(self.prompts.await_count, 2)

    async def test_a_yes_is_remembered_for_that_agent_only(self):
        self.stop()
        await self.call()
        await self.call()
        self.assertEqual(self.prompts.await_count, 1)
        await self.call(arguments=OTHER)
        self.assertEqual(self.prompts.await_count, 2)

    async def test_stopping_the_agent_again_takes_the_yes_back(self):
        self.stop()
        await self.call()
        self.stop(key="lane-2")
        await self.call()
        self.assertEqual(self.prompts.await_count, 2)

    async def test_a_no_does_not_run_it_and_is_not_asked_again(self):
        self.stop()
        self.prompts.return_value = False
        first = await self.call()
        self.assertEqual((first.status, first.error_type), (ToolExecutionStatus.FAILURE, ToolErrorType.PERMISSION))
        self.assertIn("the user was asked", first.error_message)
        self.assertIn("said no", first.error_message)
        self.assertNotIn("in time", first.error_message)
        self.assertTrue(first.metadata["after_user_stop"])
        second = await self.call()
        self.assertIn("already said no", second.error_message)
        self.assertEqual(self.prompts.await_count, 1)
        self.runs["delegate_to_agent"].assert_not_awaited()
        self.assertFalse(self.ex.cancel_token.cancelled)
        await self.call(arguments=OTHER)                                        # another agent is a new question
        self.assertEqual(self.prompts.await_count, 2)

    async def test_a_parallel_call_with_a_refused_agent_in_it_is_refused(self):
        self.stop()
        self.prompts.return_value = False
        await self.call()
        result = await self.call("parallel_delegate", {"tasks": [{"agent_name": "reader", "task": "t"}, {"agent_name": "cleaner", "task": "t"}]})
        self.assertIn("already said no", result.error_message)
        self.assertEqual(self.prompts.await_count, 1)

    async def test_a_parallel_call_is_let_through_only_when_all_its_agents_are_allowed(self):
        self.stop()
        await self.call()                                                       # cleaner allowed
        both = {"tasks": [{"agent_name": "cleaner", "task": "t"}, {"agent_name": "reader", "task": "t"}]}
        await self.call("parallel_delegate", both)
        self.assertEqual(self.prompts.await_count, 2)
        await self.call("parallel_delegate", both)
        self.assertEqual(self.prompts.await_count, 2)

    async def test_coordinate_names_no_agent_so_it_is_asked_every_time(self):
        self.stop()
        await self.call("coordinate", {"goal": "g"})
        await self.call("coordinate", {"goal": "g"})
        self.assertEqual(self.prompts.await_count, 2)

    async def test_a_run_cancelled_while_it_waited_says_so_and_remembers_no_refusal(self):
        self.stop()

        async def cancelled_while_waiting(**kw):
            kw["execution"].cancel_token.cancelled = True
            return False

        self.prompts.side_effect = cancelled_while_waiting
        result = await self.call()
        self.assertIn("the run was cancelled", result.error_message)
        self.assertEqual(us.of(self.ex).refused, set())

    async def test_a_wait_nobody_answered_is_not_called_a_no(self):
        async def nobody(**kw):
            kw["outcome"]["decision"] = "timed_out"
            return False

        self.stop()
        self.prompts.side_effect = nobody
        first = await self.call()
        self.assertIn("nobody answered in time", first.error_message)
        self.assertIn("did not say no", first.error_message)
        later = await self.call()
        self.assertIn("did not answer in time", later.error_message)
        self.assertIn("did not say no", later.error_message)
        self.assertNotIn("already said no", later.error_message)
        self.assertEqual(self.prompts.await_count, 1)                            # not asked a second time
        self.runs["delegate_to_agent"].assert_not_awaited()

    async def test_a_real_no_among_unanswered_ones_is_reported_as_a_no(self):
        self.stop()
        stops = us.of(self.ex)
        stops.refused |= {"cleaner", "reader"}
        stops.unanswered |= {"reader"}
        both = {"tasks": [{"agent_name": "reader", "task": "t"}, {"agent_name": "cleaner", "task": "t"}]}
        self.assertIn("already said no", (await self.call("parallel_delegate", both)).error_message)
        alone = await self.call(arguments=OTHER)
        self.assertIn("did not answer in time", alone.error_message)

    async def test_an_unattended_run_is_refused_without_a_question(self):
        daemon = await make_execution(self.user, mode="daemon", running=True)
        self.stop(ex=daemon)
        result = await self.call(ex=daemon)
        self.assertEqual(result.status, ToolExecutionStatus.FAILURE)
        self.assertIn("unattended", result.error_message)
        self.prompts.assert_not_awaited()
        self.runs["delegate_to_agent"].assert_not_awaited()

    async def test_two_calls_at_once_ask_one_question_at_a_time(self):
        self.stop()
        open_now, most = [0], [0]

        async def slow_yes(**kw):
            open_now[0] += 1
            most[0] = max(most[0], open_now[0])
            await asyncio.sleep(0.05)
            open_now[0] -= 1
            return True

        self.prompts.side_effect = slow_yes
        await asyncio.gather(self.call(), self.call(), self.call(arguments=OTHER))
        self.assertEqual((most[0], self.prompts.await_count), (1, 2))           # the second 'cleaner' call needed no question


class TestNoAutomaticRetry(DispatchCase):

    async def run_slow(self, during=None):
        from tools.default.delegate_tool import DelegateToAgentTool
        calls = []

        async def slow(tool_self, args):
            calls.append(1)
            if during is not None:
                during()
            await asyncio.sleep(1)
            return ToolResult(result="late")

        self.runs["delegate_to_agent"] = slow
        with patch.object(DelegateToAgentTool, "execution_timeout_seconds", 0.05):
            result = await self.call()
        return result, len(calls)

    async def test_a_timed_out_delegation_is_retried_when_nothing_was_stopped(self):
        _result, calls = await self.run_slow()
        self.assertGreater(calls, 1)

    async def test_it_is_not_run_again_when_the_user_stopped_something_during_it(self):
        result, calls = await self.run_slow(during=lambda: self.stop(key="child-lane"))
        self.assertEqual(calls, 1)
        self.assertFalse(result.retryable)
        self.assertIn("Not retried", result.error_message)


# ---------------------------------------------------------------------------------------------------------------------
# 4. the approval gate
# ---------------------------------------------------------------------------------------------------------------------

class TestRefusingAtTheGate(unittest.IsolatedAsyncioTestCase):

    async def ask(self, scope, answer, timeout_seconds=30, outcome=None):
        from core.execution.redis_registry import redis_execution_registry
        from core.tools import approval
        ex = await make_execution(_uid("u"), running=True)
        await redis_execution_registry.mark_execution_running(ex.execution_id)
        client = await redis_execution_registry.connect()
        with patch.object(approval, "write_gate_marker"), patch.object(approval, "delete_gate_marker"):
            task = asyncio.ensure_future(approval.gate_approval(
                execution=ex, call_id="c1", tool_name="delegate_to_agent", authority="mutating", arguments={"agent_name": "a"},
                timeout_seconds=timeout_seconds, scope=scope, outcome=outcome))
            token = None
            for _ in range(200):
                token = await client.hget(f"execution:{ex.execution_id}", "pending_approval_token")
                if token:
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(token, "no question was asked")
            token = token.decode() if isinstance(token, bytes) else token
            if answer == "cancel":
                ex.cancel_token.cancelled = True
            elif answer != "silence":
                await approval.resolve_approval(token, approved=answer)
            approved = await asyncio.wait_for(task, 15)
        status = await client.hget(f"execution:{ex.execution_id}", "status")
        return ex, approved, status.decode() if isinstance(status, bytes) else status

    async def test_no_leaves_the_run_running(self):
        ex, approved, status = await self.ask("delegation", False)
        self.assertFalse(approved)
        self.assertEqual((ex.status, status), (ExecutionStatus.RUNNING, ExecutionStatus.RUNNING.value))
        self.assertFalse(ex.cancel_token.cancelled)
        self.assertEqual(ex.cancel_reason, "")

    async def test_no_answer_in_time_leaves_the_run_running_too(self):
        ex, approved, _status = await self.ask("delegation", "silence", timeout_seconds=1)
        self.assertFalse(approved)
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)
        self.assertFalse(ex.cancel_token.cancelled)

    async def test_a_cancel_of_the_run_while_it_waits_still_cancels(self):
        ex, approved, _status = await self.ask("delegation", "cancel")
        self.assertFalse(approved)
        self.assertEqual(ex.status, ExecutionStatus.CANCELLED)

    async def test_a_yes_resumes_and_is_not_remembered_for_the_conversation(self):
        from core.tools.approval import is_conversation_approved
        ex, approved, _status = await self.ask("delegation", True)
        self.assertTrue(approved)
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)
        self.assertFalse(await is_conversation_approved(ex.conversation_id))
        self.assertFalse(await is_conversation_approved(ex.conversation_id, scope="delegation"))

    async def test_the_gate_says_which_way_it_ended(self):
        for answer, timeout, said in ((True, 30, "approved"), (False, 30, "rejected"), ("silence", 1, "timed_out"), ("cancel", 30, "cancelled")):
            with self.subTest(said):
                outcome = {}
                await self.ask("delegation", answer, timeout_seconds=timeout, outcome=outcome)
                self.assertEqual(outcome, {"decision": said})

    async def test_refusing_an_ordinary_tool_still_cancels_the_run(self):
        ex, approved, _status = await self.ask("tool", False)
        self.assertFalse(approved)
        self.assertEqual(ex.status, ExecutionStatus.CANCELLED)
        self.assertTrue(ex.cancel_token.cancelled)
        self.assertEqual(ex.cancel_reason, "user_rejected_tool")


class TestWhoIsAsking(unittest.IsolatedAsyncioTestCase):
    """A background helper's question and its row carry its name, as a daemon's do."""

    async def waiting(self, mode, name):
        from core.broker import local_broker
        from core.execution.redis_registry import redis_execution_registry
        from core.tools import approval
        ex = await make_execution(_uid("u"), mode=mode, running=True)
        ex.caller_agent_name = name
        await redis_execution_registry.mark_execution_running(ex.execution_id)
        feed = local_broker.subscribe_events(ex.user_id)
        self.addCleanup(local_broker.unsubscribe_events, ex.user_id, feed)
        for target in ("write_gate_marker", "delete_gate_marker"):
            patcher = patch.object(approval, target)
            patcher.start()
            self.addCleanup(patcher.stop)
        task = asyncio.ensure_future(approval.gate_approval(
            execution=ex, call_id="c1", tool_name="shell", authority="mutating", arguments={}, timeout_seconds=30, scope="tool"))
        self.addCleanup(task.cancel)
        event = {}
        while event.get("event") != "execution.awaiting_approval":
            event = await asyncio.wait_for(feed.queue.get(), 5)
        from api.executions import list_running_executions
        row = next(r for r in await list_running_executions(auth={"user_id": ex.user_id}) if r.execution_id == ex.execution_id)
        await approval.resolve_approval(event["approval_token"], approved=True)
        await asyncio.wait_for(task, 10)
        return event["daemon_name"], row.daemon_name

    async def test_a_background_helper_and_a_daemon_are_named_and_a_chat_is_not(self):
        self.assertEqual(await self.waiting("subagent_background", "scribe"), ("scribe", "scribe"))
        self.assertEqual(await self.waiting("daemon", "nightly"), ("nightly", "nightly"))
        self.assertEqual(await self.waiting("conversational", "orchestrator"), (None, None))


class TestABackgroundHelperHasItsNameFromTheStart(Base):

    async def test_before_it_has_run_a_step_and_after_it_ends(self):
        from core.execution import execution_registry
        parent = await make_execution(_uid("u"), FakeShadow())
        with patch("core.events_publisher.publish_user_event", new=AsyncMock()), \
             patch("tools.default.delegate_tool.DelegateToAgentTool._run_and_finalize", new=AsyncMock()):
            result = (await asyncio.wait_for(await self.start(parent, args={"background": True}), 5)).result
            child = execution_registry.get_by_id(result["execution_id"])
            self.assertEqual(child.caller_agent_name, "scribe")                  # before its own loop has set anything
        self.assertEqual(parent.caller_agent_name, "orchestrator")


# ---------------------------------------------------------------------------------------------------------------------
# 5. the stop call
# ---------------------------------------------------------------------------------------------------------------------

class TestTheStopCall(unittest.IsolatedAsyncioTestCase):

    async def test_the_reason_is_optional_noted_and_limited(self):
        from api import delegations as api
        from api import deps
        from core.auth.dependencies import get_current_auth
        from core.db.models import User
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        dg._LIVE.clear()
        self.addCleanup(dg._LIVE.clear)
        user = _uid("u")
        async with AsyncSessionLocal() as db:
            db.add(User(id=user, email=f"{user}@test.local", username=user, password_hash="x"))
            await db.commit()
            conv = (await DBRepo.create_conversation(db, user_id=user, title="dlg")).id
        lane = await write_lane(StreamRef.conversation(user, conv), "dyn-scribe-0000aaaa", 1, finished=False)
        owner = SimpleNamespace(user_id=user, conversation_id=conv)
        dg.register(owner, lane, parent_call_id="call-1", agent_name="scribe", token=dg.Token(), task="write it")
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[get_current_auth] = lambda: {"user_id": user}

        async def _db():
            async with AsyncSessionLocal() as session:
                yield session

        app.dependency_overrides[deps.get_db] = _db
        url = f"/conversations/{conv}/delegations/dyn-scribe-0000aaaa/cancel"

        def post(**kw):
            with TestClient(app) as client:
                return client.post(url, **kw)

        self.assertEqual((await asyncio.to_thread(post, json={"reason": "x" * 501})).status_code, 422)
        self.assertEqual(us.count(owner), 0)                                       # the refused request stopped nothing
        self.assertEqual((await asyncio.to_thread(post)).status_code, 200)         # no body, as before
        self.assertEqual([s.reason for s in us.of(owner).items], [None])
        self.assertEqual((await asyncio.to_thread(post, json={"reason": "  wrong\nfolder "})).status_code, 200)
        self.assertEqual([(s.reason, s.task) for s in us.of(owner).items], [("wrong folder", "write it")])


# ---------------------------------------------------------------------------------------------------------------------
# 6. a plan run
# ---------------------------------------------------------------------------------------------------------------------

class TestThePlanRun(unittest.IsolatedAsyncioTestCase):

    async def drive(self, ledger):
        """The real plan loop: the first step fails its check, so there is a re-plan, then the closing check."""
        from core.execution import pev_runner
        from core.execution.plan_verifier import PlanVerificationResult
        from core.execution.verifier import VerificationResult

        class Agent:
            def __init__(self):
                self.calls = []

            async def call(self, messages, stream=True):
                self.calls.append(messages)
                yield TextChunk(content="worked on it")

        agent, seen = Agent(), {"verify": [], "replan": [], "plan_verify": []}
        verdicts = iter([False, True, True])

        async def verify(**kw):
            seen["verify"].append(kw)
            return VerificationResult(passed=next(verdicts), summary="s", issues="i")

        async def replan(**kw):
            seen["replan"].append(kw)
            return [{"index": 0, "title": "Report", "description": "report", "status": "pending"},
                    {"index": 1, "title": "Finish", "description": "finish", "status": "pending"}]

        async def verify_plan(**kw):
            seen["plan_verify"].append(kw)
            return PlanVerificationResult(verdict="success", message="")

        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
        session_cm.__aexit__ = AsyncMock(return_value=False)
        repo = MagicMock()
        for name in ("create", "update_steps", "update_status", "update_goal_verification"):
            setattr(repo, name, AsyncMock())
        execution = MagicMock(execution_id="e1", conversation_id="c1")
        execution.cancel_token = MagicMock(cancelled=False)
        execution.final_answer_override = None
        execution.status = ExecutionStatus.RUNNING
        execution.user_registry = None
        execution.delegation_stops = ledger
        plan = {"goal": "g", "success_criteria": ["g"],
                "steps": [{"index": 0, "title": "Clean up", "description": "d", "status": "pending"},
                          {"index": 1, "title": "Report", "description": "d", "status": "pending"}]}
        with patch.object(pev_runner.planner_engine, "generate", new=AsyncMock(return_value=plan)), \
             patch.object(pev_runner.planner_engine, "replan", new=replan), \
             patch.object(pev_runner.verifier_engine, "verify", new=verify), \
             patch.object(pev_runner.plan_verifier_engine, "verify_plan", new=verify_plan), \
             patch.object(pev_runner, "PlanRepo", repo), \
             patch.object(pev_runner, "AsyncSessionLocal", return_value=session_cm):
            async for _chunk in pev_runner._pev_stream(execution=execution, agent=agent, base_messages=[{"role": "user", "content": "go"}],
                                                       user_id="u", require_plan_approval=False):
                pass
        return agent, seen

    async def test_after_a_stop_every_model_that_decides_is_told(self):
        ledger = stopped(reason="wrong folder")
        agent, seen = await self.drive(ledger)
        self.assertEqual(seen["replan"][0]["user_stops_block"], words.block(ledger, "replan"))
        self.assertEqual(seen["verify"][0]["user_stops_block"], words.block(ledger, "verifier"))
        self.assertEqual(seen["plan_verify"][0]["user_stops_block"], words.block(ledger, "plan_verifier"))
        self.assertGreaterEqual(len(agent.calls), 3)
        for messages in agent.calls:
            self.assertIn(words.block(ledger, "step"), messages[-1]["content"])

    async def test_with_nothing_stopped_the_prompts_are_unchanged(self):
        agent, seen = await self.drive(None)
        for calls in seen.values():
            self.assertTrue(calls)
            self.assertNotIn("user_stops_block", calls[0])
        self.assertNotIn("Stopped by the user", agent.calls[0][-1]["content"])


class TestTheEnginesUseTheBlock(unittest.IsolatedAsyncioTestCase):

    BLOCK = "## Stopped by the user in this run\n- Helper 'x'"
    SESSION = {"provider": "openai", "model": "gpt-x"}

    async def sent(self, make_call, reply):
        llm = AsyncMock(return_value=reply)
        with patch("config.settings.get_user_session", return_value=self.SESSION), \
             patch("core.providers.fallback_call.call_llm_with_fallback", new=llm):
            result = await make_call()
        return llm.await_args.kwargs["messages"][0]["content"], result

    async def test_the_step_checker(self):
        from core.execution.verifier import VerifierEngine
        step = {"index": 0, "title": "t", "description": "d"}
        with_block, _ = await self.sent(lambda: VerifierEngine().verify(step=step, execution_output="o", user_id="u", user_stops_block=self.BLOCK),
                                        '{"passed": true}')
        without, _ = await self.sent(lambda: VerifierEngine().verify(step=step, execution_output="o", user_id="u"), '{"passed": true}')
        self.assertTrue(with_block.startswith(self.BLOCK))
        self.assertNotIn("Stopped by the user", without)

    async def test_the_closing_check(self):
        from core.execution.plan_verifier import PlanVerifierEngine
        kw = dict(goal="g", success_criteria=["c"], step_record_trail="t", draft_closing_summary="d", user_id="u")
        content, _ = await self.sent(lambda: PlanVerifierEngine().verify_plan(**kw, user_stops_block=self.BLOCK), '{"verdict": "success"}')
        self.assertTrue(content.startswith(self.BLOCK))

    def replan_call(self, **kw):
        from core.execution.planner import PlannerEngine
        failed = {"index": 0, "title": "Delete the files", "description": "d"}
        return PlannerEngine().replan(goal="g", completed_steps=[], failed_step=failed, remaining_steps=[], user_id="u", **kw)

    async def test_the_replanner_gets_it_last(self):
        content, _ = await self.sent(lambda: self.replan_call(user_stops_block=self.BLOCK), '[{"title": "a", "description": "b"}]')
        self.assertIn(self.BLOCK, content)
        self.assertGreater(content.index(self.BLOCK), content.index("Delete the files"))
        self.assertTrue(content.rstrip().endswith("JSON array of step objects."))

    async def test_after_a_stop_the_steps_the_replanner_left_out_are_not_put_back(self):
        from core.execution.planner import PlannerEngine
        failed = {"index": 0, "title": "Delete the files", "description": "d"}
        rest = [{"index": 1, "title": "Delete the rest", "description": "d"}, {"index": 2, "title": "Check", "description": "d"}]
        call = lambda **kw: PlannerEngine().replan(goal="g", completed_steps=[], failed_step=failed, remaining_steps=rest, user_id="u", **kw)
        one = '[{"title": "Ask the user", "description": "ask"}]'
        _, steps = await self.sent(lambda: call(user_stops_block=self.BLOCK), one)
        self.assertEqual([s["title"] for s in steps], ["Ask the user"])
        _, steps = await self.sent(lambda: call(), one)                          # without a stop the safeguard still restores them
        self.assertEqual([s["title"] for s in steps], ["Ask the user", "Delete the rest", "Check"])
        _, steps = await self.sent(lambda: call(user_stops_block=self.BLOCK), "[]")
        self.assertEqual([s["title"] for s in steps], ["Report what was stopped"])

    async def test_a_replan_that_cannot_be_made_does_not_retry_what_was_stopped(self):
        _, steps = await self.sent(lambda: self.replan_call(user_stops_block=self.BLOCK), "not json")
        self.assertEqual(steps[0]["title"], "Report what was stopped")
        self.assertIn("Do not do that work", steps[0]["description"])
        _, steps = await self.sent(lambda: self.replan_call(), "not json")
        self.assertEqual(steps[0]["title"], "Retry failed step")
        with patch("config.settings.get_user_session", return_value={}):
            steps = await self.replan_call(user_stops_block=self.BLOCK)
        self.assertEqual(steps[0]["title"], "Report what was stopped")


if __name__ == "__main__":
    unittest.main()
