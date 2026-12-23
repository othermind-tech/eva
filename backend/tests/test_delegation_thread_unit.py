"""
G-003 / T-04 (2026-12-02): what a delegation tells the client, and the subagent thread kept in the record.

  1. core/progress/delegation.py: the depth limit, the fields of a frame, token counting, the lane records (best effort)
  2. the real delegate_to_agent tool (with a fake child engine): the frames carry model, description, start, duration and tokens;
     a nested delegation says which delegation it is inside; the depth limit refuses; a lane is recorded
  3. parallel_delegate and coordinate: the same fields, a depth per child, one id per child of a coordinated run
  4. reading the record back (core/record/delegations.py): the list, one thread, a lane from before this change, daemon runs
  5. where records go for a daemon run (the stray `conversations/<daemon id>` folder is gone) and the cleaner's view of that folder
  6. the endpoints (api/delegations.py), including who may read what
  7. the final checklists on the record, the `tasks` row of a reload, and the model never reads either record back
"""
from __future__ import annotations

import os
import pathlib
import shutil
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core.progress import delegation as dg
from core.progress import tasks as T
from core.record import context as rc
from core.record import delegations, view
from core.record.backend import StreamRef, get_backend
from core.record.recorder import RecordWriter


def _uid(p="dt"):
    return f"{p}-{uuid.uuid4().hex[:8]}"


class FakeShadow:
    def __init__(self):
        self.events = []

    async def append(self, payload):
        self.events.append(payload)

    def frames(self, event=None):
        return [e for e in self.events if e.get("type") == "subagent" and (event is None or e.get("event") == event)]


async def make_execution(user, shadow=None, mode="plan_execute", conversation_id=None):
    from core.execution import execution_registry
    ex = await execution_registry.create_execution_record(conversation_id=conversation_id or _uid("conv"), user_id=user, session_id="",
                                                           execution_mode=mode, execution_id=_uid("ex"))
    ex.shadow = shadow
    return ex


PLAN = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])


def fake_engine(script):
    """An engine class whose call() yields what `script(execution, record_sink)` produces: chunks, and lane records via the sink."""
    class Engine:
        def __init__(self, **kw):
            self.execution, self.sink = kw["execution"], kw.get("record_sink")

        async def call(self, messages, stream=True):
            async for chunk in script(self.execution, self.sink):
                yield chunk
    return Engine


def say(text):
    return SimpleNamespace(type="text", content=text)


def used(prompt, completion):
    return SimpleNamespace(type="usage", prompt_tokens=prompt, completion_tokens=completion)


async def simple_script(execution, sink):
    if sink is not None:
        await sink.model_call({"provider": "openai", "model": "gpt-x", "text": "I looked it up",
                               "tool_calls": [{"id": "t1", "name": "web_search", "arguments": {"q": "x"}}],
                               "usage": {"prompt_tokens": 40, "completion_tokens": 10}})
        await sink.tool_results([], [(SimpleNamespace(call_id="t1", tool_name="web_search", arguments={"q": "x"}), {"ok": True, "result": "found"})])
    yield say("I looked it up")
    yield SimpleNamespace(type="tool_call", tool_name="web_search", arguments={"q": "x"})
    yield used(40, 10)
    yield say(" and it says yes")
    yield used(25, 5)


async def delegate(parent, call_id="call-1", agent="scribe", script=simple_script, args=None, description=None):
    from config.settings import set_user_session
    from tools.default.delegate_tool import DelegateToAgentTool
    set_user_session(parent.user_id, provider="openai", model="gpt-x")
    tool = DelegateToAgentTool()
    tool.execution = parent
    if call_id:
        tool.call_id = call_id
    cfg = SimpleNamespace(id=None, name=agent, description=description, system_prompt="s", provider=None, model=None, tools=[], max_steps=3) \
        if description else None
    patches = [patch("core.providers.usability.resolve_child_target", return_value=PLAN), patch("core.agent_engine.AgentEngine", fake_engine(script))]
    if cfg is not None:
        patches.append(patch("core.agents.registry.subagent_registry.get", new=AsyncMock(return_value=cfg)))
    for p in patches:
        p.start()
    try:
        return await tool.run({"agent_name": agent, "task": "look it up", **(args or {})})
    finally:
        for p in reversed(patches):
            p.stop()


# ---------------------------------------------------------------------------------------------------------------------
# 1. the helper
# ---------------------------------------------------------------------------------------------------------------------

class TestHelper(unittest.IsolatedAsyncioTestCase):

    def test_depth_and_outer_call(self):
        self.assertEqual(dg.depth_of(SimpleNamespace()), 0)
        self.assertEqual(dg.depth_of(SimpleNamespace(delegation_depth=2)), 2)
        self.assertEqual(dg.depth_of(SimpleNamespace(delegation_depth="x")), 0)
        self.assertIsNone(dg.outer_call(SimpleNamespace()))
        self.assertEqual(dg.outer_call(SimpleNamespace(caller_call_id="c1")), "c1")

    def test_the_limit(self):
        with patch.object(dg, "MAX_DEPTH", 3):
            self.assertIsNone(dg.depth_refusal(SimpleNamespace(delegation_depth=2), "delegate_to_agent"))
            msg = dg.depth_refusal(SimpleNamespace(delegation_depth=3), "delegate_to_agent")
            self.assertIn("delegate_to_agent was not run", msg)
            self.assertIn("EVA_MAX_SUBAGENT_DEPTH=3", msg)
        with patch.object(dg, "MAX_DEPTH", 0):
            self.assertIsNotNone(dg.depth_refusal(SimpleNamespace(), "x"))                 # 0 = no delegation at all

    def test_the_setting_is_read_from_the_environment(self):
        from config import settings
        self.assertEqual(settings.MAX_SUBAGENT_DEPTH, 3)

    def test_started_fields(self):
        f = dg.started_fields(provider="p", model="m", description="", parent_delegation=None, depth=1)
        self.assertEqual((f["provider"], f["model"], f["description"], f["parent_delegation"], f["depth"]), ("p", "m", None, None, 1))
        self.assertIsInstance(f["started_at"], float)

    def test_usage_sums_and_ignores_junk(self):
        u = dg.Usage()
        u.add(SimpleNamespace(prompt_tokens=10, completion_tokens=2))
        u.add(SimpleNamespace(prompt_tokens=None, completion_tokens="x"))
        u.add(SimpleNamespace())
        u.add(SimpleNamespace(prompt_tokens=5, completion_tokens=1))
        self.assertEqual(u.as_dict(), {"prompt": 15, "completion": 3})

    def test_finished_fields(self):
        import time
        u = dg.Usage()
        u.add(SimpleNamespace(prompt_tokens=3, completion_tokens=4))
        f = dg.finished_fields(provider="p", model="m", started_monotonic=time.monotonic() - 1.5, usage=u)
        self.assertGreaterEqual(f["duration_ms"], 1500)
        self.assertEqual((f["provider"], f["model"], f["tokens"]), ("p", "m", {"prompt": 3, "completion": 4}))

    async def test_recording_is_best_effort_and_clips_the_answer(self):
        await dg.record(None, "start", {"a": 1})
        lane = MagicMock()
        lane.event = AsyncMock(side_effect=RuntimeError("disk full"))
        await dg.record(lane, "end", {"final_text": "x"})
        lane.event = AsyncMock()
        await dg.record(lane, "end", {"final_text": "y" * 9000, "status": "completed"})
        phase_and_canon = lane.event.await_args.args
        self.assertEqual(phase_and_canon[0], "delegation")
        self.assertEqual(len(phase_and_canon[1]["final_text"]), dg.MAX_FINAL_TEXT_CHARS)
        self.assertEqual(phase_and_canon[1]["phase"], "end")


# ---------------------------------------------------------------------------------------------------------------------
# 2. delegate_to_agent
# ---------------------------------------------------------------------------------------------------------------------

class TestDelegateFrames(unittest.IsolatedAsyncioTestCase):

    async def test_started_says_where_it_runs_and_what_it_is_for(self):
        user, shadow = _uid("u"), FakeShadow()
        from config.settings import set_user_session
        set_user_session(user, provider="openai", model="gpt-x")
        parent = await make_execution(user, shadow)
        await delegate(parent, "call-7", description="Looks things up on the web")
        started = shadow.frames("started")[0]
        self.assertEqual((started["provider"], started["model"], started["description"]), ("openai", "gpt-x", "Looks things up on the web"))
        self.assertEqual((started["parent_call_id"], started["parent_delegation"], started["depth"]), ("call-7", None, 1))
        self.assertIsInstance(started["started_at"], float)

    async def test_a_dynamic_agent_has_no_description(self):
        user, shadow = _uid("u"), FakeShadow()
        parent = await make_execution(user, shadow)
        await delegate(parent)
        self.assertIsNone(shadow.frames("started")[0]["description"])

    async def test_completed_says_how_long_and_how_many_tokens(self):
        user, shadow = _uid("u"), FakeShadow()
        parent = await make_execution(user, shadow)
        await delegate(parent)
        done = shadow.frames("completed")[0]
        self.assertTrue(done["success"])
        self.assertEqual(done["tokens"], {"prompt": 65, "completion": 15})
        self.assertIsInstance(done["duration_ms"], int)
        self.assertEqual((done["provider"], done["model"]), ("openai", "gpt-x"))
        self.assertEqual(done["content"], "I looked it up and it says yes")

    async def test_a_failed_run_says_so_with_the_same_fields(self):
        async def failing(execution, sink):
            yield say("starting")
            yield used(5, 1)
            yield SimpleNamespace(type="error", message="provider down")
        user, shadow = _uid("u"), FakeShadow()
        parent = await make_execution(user, shadow)
        await delegate(parent, script=failing)
        failed = shadow.frames("failed")[0]
        self.assertEqual((failed["content"], failed["tokens"]), ("provider down", {"prompt": 5, "completion": 1}))
        self.assertFalse(shadow.frames("completed")[0]["success"])

    async def test_the_markers_are_given_back_when_it_is_over(self):
        user = _uid("u")
        parent = await make_execution(user, FakeShadow())
        await delegate(parent)
        self.assertEqual(dg.depth_of(parent), 0)
        self.assertIsNone(dg.outer_call(parent))


class TestNesting(unittest.IsolatedAsyncioTestCase):

    async def test_a_delegation_inside_a_delegation_says_which_one_it_is_inside(self):
        user, shadow = _uid("u"), FakeShadow()
        parent = await make_execution(user, shadow)

        async def outer_script(execution, sink):
            await delegate(execution, "call-inner", agent="helper")             # the subagent delegates again, on the same stream
            yield say("done")
        await delegate(parent, "call-outer", agent="scribe", script=outer_script)
        by_agent = {f["agent_name"]: f for f in shadow.frames("started")}
        self.assertEqual((by_agent["scribe"]["parent_call_id"], by_agent["scribe"]["parent_delegation"], by_agent["scribe"]["depth"]),
                         ("call-outer", None, 1))
        self.assertEqual((by_agent["helper"]["parent_call_id"], by_agent["helper"]["parent_delegation"], by_agent["helper"]["depth"]),
                         ("call-inner", "call-outer", 2))

    async def test_the_limit_refuses_with_a_message_the_model_can_act_on(self):
        user, shadow = _uid("u"), FakeShadow()
        parent = await make_execution(user, shadow)
        parent.delegation_depth = dg.MAX_DEPTH
        result = await delegate(parent)
        self.assertIn("was not run", result.result["error"])
        self.assertEqual(shadow.events, [])                                          # nothing started

    async def test_a_chain_stops_at_the_limit(self):
        user, shadow = _uid("u"), FakeShadow()
        parent = await make_execution(user, shadow)
        seen = []

        async def chain(execution, sink):
            result = await delegate(execution, f"call-{len(seen)}", agent=f"a{len(seen)}", script=chain)
            seen.append(result.result)
            yield say("ok")
        with patch.object(dg, "MAX_DEPTH", 2):
            await delegate(parent, "call-top", agent="a-top", script=chain)
        depths = sorted(f["depth"] for f in shadow.frames("started"))
        self.assertEqual(depths, [1, 2])                                             # the third level was refused
        self.assertTrue(any(isinstance(r, dict) and "was not run" in str(r.get("error", "")) for r in seen))


# ---------------------------------------------------------------------------------------------------------------------
# 3. parallel_delegate and coordinate
# ---------------------------------------------------------------------------------------------------------------------

class TestParallelAndCoordinate(unittest.IsolatedAsyncioTestCase):

    def test_a_childs_view_knows_its_depth_and_its_outer_delegation(self):
        from tools.default.parallel_delegate_tool import _ExecutionView
        real = SimpleNamespace(caller_agent_name="orchestrator", caller_call_id="call-outer", delegation_depth=1)
        child = _ExecutionView(real, "helper", "call-p#0")
        self.assertEqual((child.delegation_depth, child.parent_delegation), (2, "call-outer"))
        grandchild = _ExecutionView(child, "deeper", "call-q#0")
        self.assertEqual((grandchild.delegation_depth, grandchild.parent_delegation), (3, "call-p#0"))
        self.assertEqual(real.delegation_depth, 1)                                   # the real execution is not touched

    async def test_the_child_runner_sends_the_same_fields(self):
        from tools.default import parallel_delegate_tool as pd
        shadow = FakeShadow()
        real = SimpleNamespace(execution_id="ex-1", shadow=shadow, blackboard=None, cancel_token=None, user_registry=None, session_id="s",
                               user_id="u", conversation_id="c", caller_call_id="call-outer", delegation_depth=0)
        view_ = pd._ExecutionView(real, "researcher", "call-5#0")
        task = SimpleNamespace(agent_name="researcher", task="x", context=None)
        cfg = SimpleNamespace(max_steps=2, tools=[], system_prompt="s", provider=None, model=None, description="Reads docs")
        with patch("core.providers.usability.resolve_child_target", return_value=PLAN), patch("core.agent_engine.AgentEngine", fake_engine(simple_script)):
            await pd._run_one(task=task, view=view_, cfg=cfg, provider="openai", model="gpt-x", api_key="", write_to_blackboard=False)
        started, done = shadow.frames("started")[0], shadow.frames("completed")[0]
        self.assertEqual((started["description"], started["parent_call_id"], started["parent_delegation"], started["depth"]),
                         ("Reads docs", "call-5#0", "call-outer", 1))
        self.assertEqual((done["tokens"], done["success"]), ({"prompt": 65, "completion": 15}, True))

    async def test_parallel_delegate_refuses_at_the_limit(self):
        from tools.default import parallel_delegate_tool as pd
        tool = pd.ParallelDelegateTool()
        tool.execution = SimpleNamespace(delegation_depth=dg.MAX_DEPTH, user_id="u")
        result = await tool.run({"tasks": [{"agent_name": "a", "task": "x"}]})
        self.assertIn("was not run", result.result["error"])

    async def test_coordinate_refuses_at_the_limit(self):
        from tools.default.coordinate_tool import CoordinateTool
        tool = CoordinateTool()
        tool.execution = SimpleNamespace(delegation_depth=dg.MAX_DEPTH, user_id="u")
        result = await tool.run({"goal": "do things", "agents": ["a"]})
        self.assertIn("was not run", result.result["error"])

    def test_coordinate_hands_its_call_id_to_both_kinds_of_phase(self):
        """The run needs a model to plan, so this reads the code: both phase runners get the call's id."""
        import inspect
        from tools.default.coordinate_tool import CoordinateTool
        src = inspect.getsource(CoordinateTool.run)
        self.assertEqual(src.count('call_id=getattr(self, "call_id", None)'), 2)

    def test_every_child_of_a_coordinated_run_has_its_own_id(self):
        from tools.default.coordinate_tool import _child_id
        self.assertEqual(_child_id("call-9", 2, 1), "call-9#p2.1")
        self.assertIsNone(_child_id(None, 1, 0))
        self.assertEqual(len({_child_id("c", p, i) for p in (1, 2) for i in (0, 1)}), 4)

    async def test_the_phases_hand_the_ids_to_the_children(self):
        from tools.default import coordinate_tool as ct
        seen = []

        async def fake_run_one(task, view_, *a, **kw):
            seen.append((task.agent_name, view_.caller_call_id))
            return {"agent_name": task.agent_name, "status": "completed", "output": "ok"}
        tasks = [SimpleNamespace(agent_name="scribe", task="a", context=None), SimpleNamespace(agent_name="scribe", task="b", context=None)]
        phase_p = SimpleNamespace(phase=1, execution="parallel", tasks=tasks)
        phase_s = SimpleNamespace(phase=2, execution="sequential", tasks=tasks)
        real = SimpleNamespace(caller_agent_name="orchestrator", delegation_depth=0, caller_call_id=None)
        cfgs = {"scribe": SimpleNamespace()}
        with patch.object(ct, "_run_one", fake_run_one):
            await ct._execute_parallel_phase(phase_p, real, cfgs, "p", "m", "", "", {}, call_id="call-9")
            await ct._execute_sequential_phase(phase_s, real, cfgs, "p", "m", "", "", {}, call_id="call-9")
        self.assertEqual(seen, [("scribe", "call-9#p1.0"), ("scribe", "call-9#p1.1"), ("scribe", "call-9#p2.0"), ("scribe", "call-9#p2.1")])


# ---------------------------------------------------------------------------------------------------------------------
# 4. reading the record back
# ---------------------------------------------------------------------------------------------------------------------

class TestRecordedThreads(unittest.IsolatedAsyncioTestCase):

    async def setup_run(self, script=simple_script, call_id="call-1", agent="scribe", conversation_id=None):
        self.user = _uid("u")
        self.conv = conversation_id or _uid("conv")
        self.shadow = FakeShadow()
        self.parent = await make_execution(self.user, self.shadow, conversation_id=self.conv)
        self.ref = StreamRef.conversation(self.user, self.conv)
        await delegate(self.parent, call_id, agent=agent, script=script)

    async def test_the_delegation_is_listed_with_what_the_frames_said(self):
        await self.setup_run()
        got = delegations.list_delegations(self.ref)
        self.assertTrue(got["record_available"])
        row = got["delegations"][0]
        self.assertEqual((row["agent_name"], row["parent_call_id"], row["parent_delegation"], row["depth"]), ("scribe", "call-1", None, 1))
        self.assertEqual((row["provider"], row["model"], row["status"], row["background"]), ("openai", "gpt-x", "completed", False))
        self.assertEqual((row["tokens"], row["final_text"]), ({"prompt": 65, "completion": 15}, "I looked it up and it says yes"))
        self.assertIsInstance(row["duration_ms"], int)
        self.assertTrue(row["lane_id"].startswith("dyn-scribe-"))

    async def test_the_thread_has_the_model_text_the_tool_call_and_its_result(self):
        await self.setup_run()
        lane = delegations.list_delegations(self.ref)["delegations"][0]["lane_id"]
        thread = delegations.read_thread(self.ref, lane)
        types = [s["type"] for s in thread["steps"]]
        self.assertEqual(types, ["model", "tool"])
        self.assertEqual(thread["steps"][0]["text"], "I looked it up")
        self.assertEqual((thread["steps"][1]["tool"], thread["steps"][1]["ok"]), ("web_search", True))
        self.assertEqual(thread["delegation"]["final_text"], "I looked it up and it says yes")
        self.assertFalse(thread["truncated"])

    async def test_two_delegations_to_one_agent_are_two_rows_with_their_own_ids(self):
        await self.setup_run(call_id="call-A")
        await delegate(self.parent, "call-B", agent="scribe")
        rows = delegations.list_delegations(self.ref)["delegations"]
        self.assertEqual(sorted(r["parent_call_id"] for r in rows), ["call-A", "call-B"])
        self.assertEqual(len({r["lane_id"] for r in rows}), 2)

    async def test_a_failed_delegation_is_listed_as_failed_with_the_error(self):
        async def failing(execution, sink):
            yield say("trying")
            yield SimpleNamespace(type="error", message="provider down")
        await self.setup_run(script=failing)
        row = delegations.list_delegations(self.ref)["delegations"][0]
        self.assertEqual((row["status"], row["final_text"]), ("failed", "provider down"))

    async def test_one_that_never_finished_and_runs_nowhere_is_interrupted(self):
        await self.setup_run()
        lane = delegations.list_delegations(self.ref)["delegations"][0]["lane_id"]
        folder = get_backend().folder(self.ref.lane(lane))
        import json
        seg = sorted(folder.glob("*.jsonl"))[0]
        lines = [ln for ln in seg.read_text(encoding="utf-8").splitlines() if '"phase": "end"' not in ln and '"phase":"end"' not in ln]
        seg.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(delegations.list_delegations(self.ref)["delegations"][0]["status"], "interrupted")

    async def test_a_lane_from_before_this_change_is_still_listed(self):
        user, conv = _uid("u"), _uid("conv")
        old = RecordWriter.for_conversation(user, conv).lane_writer("researcher-12345678")
        await old.model_call({"provider": "ollama", "model": "m1", "text": "old answer"})
        row = delegations.list_delegations(StreamRef.conversation(user, conv))["delegations"][0]
        self.assertEqual((row["agent_name"], row["parent_call_id"], row["provider"], row["model"], row["status"]),
                         ("researcher", None, "ollama", "m1", "unknown"))

    async def test_a_parallel_child_opens_its_lane_with_the_same_facts(self):
        from tools.default import parallel_delegate_tool as pd
        user, conv = _uid("u"), _uid("conv")
        real = await make_execution(user, FakeShadow(), conversation_id=conv)
        real.caller_call_id = "call-outer"
        child = pd._ExecutionView(real, "researcher", "call-5#0")
        task = SimpleNamespace(agent_name="researcher", task="x", context=None)
        cfg = SimpleNamespace(max_steps=2, tools=[], system_prompt="s", provider=None, model=None, description="Reads docs")
        with patch("core.providers.usability.resolve_child_target", return_value=PLAN), patch("core.agent_engine.AgentEngine", fake_engine(simple_script)):
            await pd._run_one(task=task, view=child, cfg=cfg, provider="openai", model="gpt-x", api_key="", write_to_blackboard=False)
        row = delegations.list_delegations(StreamRef.conversation(user, conv))["delegations"][0]
        self.assertEqual((row["parent_call_id"], row["parent_delegation"], row["depth"], row["description"], row["status"]),
                         ("call-5#0", "call-outer", 1, "Reads docs", "completed"))
        self.assertEqual((row["tokens"], row["provider"], row["model"]), ({"prompt": 65, "completion": 15}, "openai", "gpt-x"))

    async def test_a_lane_id_must_be_one_of_the_listed_lanes_exactly(self):
        user, conv = _uid("u"), _uid("conv")
        lane = RecordWriter.for_conversation(user, conv).lane_writer("a_b")
        await lane.model_call({"provider": "p", "model": "m", "text": "hi"})
        ref = StreamRef.conversation(user, conv)
        self.assertIsNotNone(delegations.read_thread(ref, "a_b"))
        self.assertIsNone(delegations.read_thread(ref, "a b"))          # it sanitises to the same folder, but it is not that lane's id

    async def test_each_delegation_gets_its_own_closing_list_even_for_the_same_agent(self):
        async def list_a(execution, sink):
            await T.set_list(execution, [{"title": "A only", "status": "done"}])
            yield say("a")

        async def list_b(execution, sink):
            await T.set_list(execution, [{"title": "B one", "status": "done"}, {"title": "B two", "status": "done"}])
            yield say("b")
        await self.setup_run(script=list_a, call_id="call-A")
        await delegate(self.parent, "call-B", script=list_b)
        await T.finish_run(self.parent)
        for row in delegations.list_delegations(self.ref)["delegations"]:
            titles = [t["title"] for t in delegations.read_thread(self.ref, row["lane_id"])["tasks"]]
            self.assertEqual(titles, ["A only"] if row["parent_call_id"] == "call-A" else ["B one", "B two"])

    async def test_no_record_is_not_an_error(self):
        self.assertEqual(delegations.list_delegations(StreamRef.conversation("u", _uid("none"))), {"record_available": False, "delegations": [], "total": 0, "next_before": None})
        await self.setup_run()
        self.assertIsNone(delegations.read_thread(self.ref, "no-such-lane"))

    async def test_the_final_checklist_of_that_delegation_comes_with_the_thread(self):
        async def with_list(execution, sink):
            await T.set_list(execution, [{"title": "look", "status": "done"}, {"title": "report", "status": "in_progress"}])
            yield say("ok")
        await self.setup_run(script=with_list, call_id="call-L")
        await T.finish_run(self.parent)
        lane = delegations.list_delegations(self.ref)["delegations"][0]["lane_id"]
        tasks = delegations.read_thread(self.ref, lane)["tasks"]
        self.assertEqual([t["status"] for t in tasks], ["done", "not_finished"])

    async def test_secrets_and_protected_files_are_not_shown_in_a_thread(self):
        async def leaky(execution, sink):
            await sink.tool_results([], [(SimpleNamespace(call_id="t1", tool_name="read_file", arguments={"path": "/home/u/.ssh/id_rsa"}),
                                          {"ok": True, "result": "PRIVATE KEY TEXT"})])
            yield say("done")
        await self.setup_run(script=leaky)
        lane = delegations.list_delegations(self.ref)["delegations"][0]["lane_id"]
        steps = delegations.read_thread(self.ref, lane, user_patterns=["**/.ssh/**"])["steps"]
        text = " ".join(str(s) for s in steps)
        self.assertNotIn("PRIVATE KEY TEXT", text)
        self.assertIn("left out", text)


# ---------------------------------------------------------------------------------------------------------------------
# 5. daemon runs
# ---------------------------------------------------------------------------------------------------------------------

class TestDaemonRuns(unittest.IsolatedAsyncioTestCase):

    async def test_a_subagent_of_a_daemon_run_is_recorded_under_the_run_not_in_a_stray_conversation_folder(self):
        user, daemon_id, run_id = _uid("u"), _uid("daemon"), _uid("run")
        writer = RecordWriter.for_daemon_run(user, daemon_id, run_id, execution_id=run_id)
        token = rc.set_current(writer)
        try:
            parent = await make_execution(user, FakeShadow(), mode="daemon", conversation_id=daemon_id)
            parent.execution_id = run_id
            await delegate(parent, "call-d")
            await rc.record_event(parent, "gate", {"event": "requested"})
        finally:
            rc.reset(token)
        run_ref = StreamRef.daemon_run(user, daemon_id, run_id)
        rows = delegations.list_delegations(run_ref)["delegations"]
        self.assertEqual([r["parent_call_id"] for r in rows], ["call-d"])
        self.assertFalse(get_backend().exists(StreamRef.conversation(user, daemon_id)), "nothing may be written to conversations/<daemon id>")
        self.assertIn("gate", [r["kind"] for r in get_backend().iter_records(run_ref)])

    def test_the_writer_lookup_still_finds_a_conversations_writer_and_ignores_other_ids(self):
        user = _uid("u")
        conv_writer = RecordWriter.for_conversation(user, "conv-1")
        run_writer = RecordWriter.for_daemon_run(user, "daemon-1", "run-1")
        t = rc.set_current(conv_writer)
        try:
            self.assertIs(rc.writer_for(user, "conv-1"), conv_writer)
            self.assertIsNot(rc.writer_for(user, "conv-2"), conv_writer)
        finally:
            rc.reset(t)
        t = rc.set_current(run_writer)
        try:
            self.assertIs(rc.writer_for(user, "daemon-1"), run_writer)
            self.assertIsNot(rc.writer_for(user, "daemon-2"), run_writer)
        finally:
            rc.reset(t)

    def test_the_cleaner_does_not_offer_the_folder_of_a_daemon_that_exists(self):
        from core.storage import cleaner, usage
        from core.storage.cleaner import Known, Roots
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-dlg-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        ws, tr = tmp / "ws", tmp / "tr"
        ws.mkdir()
        tr.mkdir()
        user, daemon_id, other_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        for folder in (daemon_id, other_id):
            p = tr / user / "conversations" / folder / "lanes" / "x" / "0001.jsonl"
            p.parent.mkdir(parents=True)
            p.write_bytes(b"x" * 20)
            os.utime(p, (1, 1))
        known = Known(user_id=user, all_user_ids={user}, daemon_ids={daemon_id})
        found = cleaner.scan_blocking(Roots(ws, tr, tmp), known, [cleaner.CONVERSATION_LEFTOVERS], usage.Budget(100000, 30), None, 60)[0]
        names = {i.path.parts[-3] if i.path else None for i in found.items}
        self.assertEqual(len(found.items), 1)
        self.assertNotIn(daemon_id, {pathlib.Path(i.path).name for i in found.items})
        self.assertIn(other_id, {pathlib.Path(i.path).name for i in found.items})


# ---------------------------------------------------------------------------------------------------------------------
# 6. the endpoints
# ---------------------------------------------------------------------------------------------------------------------

class TestEndpoints(unittest.IsolatedAsyncioTestCase):

    async def conversation(self, user):
        from core.db.models import User
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            if not await db.get(User, user):
                db.add(User(id=user, email=f"{user}@test.local", username=user, password_hash="x"))
                await db.commit()
            return (await DBRepo.create_conversation(db, user_id=user, title="dlg")).id

    async def test_the_owner_reads_the_list_and_a_thread_and_another_user_gets_a_404(self):
        from api import delegations as api
        from core.db.session import AsyncSessionLocal
        user, intruder = _uid("u"), _uid("u")
        conv = await self.conversation(user)
        await self.conversation(intruder)
        parent = await make_execution(user, FakeShadow(), conversation_id=conv)
        await delegate(parent, "call-1")
        async with AsyncSessionLocal() as db:
            listed = await api.conversation_delegations(conv, auth={"user_id": user}, db=db)
            self.assertEqual([d.parent_call_id for d in listed.delegations], ["call-1"])
            thread = await api.conversation_delegation(conv, listed.delegations[0].lane_id, auth={"user_id": user}, db=db)
            self.assertEqual([s["type"] for s in thread.steps], ["model", "tool"])
            for call in (api.conversation_delegations(conv, auth={"user_id": intruder}, db=db),
                         api.conversation_delegation(conv, listed.delegations[0].lane_id, auth={"user_id": intruder}, db=db),
                         api.conversation_delegations("no-such-conversation", auth={"user_id": user}, db=db)):
                with self.assertRaises(HTTPException) as caught:
                    await call
                self.assertEqual(caught.exception.status_code, 404)
            with self.assertRaises(HTTPException) as caught:
                await api.conversation_delegation(conv, "no-such-lane", auth={"user_id": user}, db=db)
            self.assertEqual(caught.exception.status_code, 404)

    async def test_a_conversation_with_no_record_answers_not_available(self):
        from api import delegations as api
        from core.db.session import AsyncSessionLocal
        user = _uid("u")
        conv = await self.conversation(user)
        async with AsyncSessionLocal() as db:
            got = await api.conversation_delegations(conv, auth={"user_id": user}, db=db)
        self.assertEqual((got.record_available, got.delegations), (False, []))

    def client(self, user):
        from api import delegations as api
        from core.auth.dependencies import get_current_auth
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[get_current_auth] = lambda: {"user_id": user, "session_id": "s"}
        return TestClient(app)

    async def test_the_daemon_run_routes_over_http(self):
        from api import delegations as api
        user, daemon_id, run_id = _uid("u"), _uid("daemon"), _uid("run")
        writer = RecordWriter.for_daemon_run(user, daemon_id, run_id, execution_id=run_id)
        token = rc.set_current(writer)
        try:
            parent = await make_execution(user, FakeShadow(), mode="daemon", conversation_id=daemon_id)
            parent.execution_id = run_id
            await delegate(parent, "call-d")
        finally:
            rc.reset(token)
        registry = MagicMock()
        registry.get = AsyncMock(side_effect=lambda uid_, name: SimpleNamespace(id=daemon_id, name=name) if (uid_, name) == (user, "nightly") else None)
        with patch.object(api, "daemon_registry", registry):
            with self.client(user) as c:
                listed = c.get(f"/daemons/nightly/runs/{run_id}/delegations")
                self.assertEqual(listed.status_code, 200)
                row = listed.json()["delegations"][0]
                self.assertEqual((row["parent_call_id"], row["agent_name"], row["status"]), ("call-d", "scribe", "completed"))
                thread = c.get(f"/daemons/nightly/runs/{run_id}/delegations/{row['lane_id']}")
                self.assertEqual(thread.status_code, 200)
                self.assertEqual([s["type"] for s in thread.json()["steps"]], ["model", "tool"])
                self.assertEqual(c.get(f"/daemons/other/runs/{run_id}/delegations").status_code, 404)             # not that user's daemon
                self.assertEqual(c.get(f"/daemons/nightly/runs/{run_id}/delegations/not-a-lane").status_code, 404)
                self.assertEqual(c.get("/daemons/nightly/runs/..%2F..%2Fx/delegations").status_code, 404)           # an id that is not an id
                self.assertEqual(c.get(f"/daemons/nightly/runs/{run_id}/delegations/..%5Cx").status_code, 404)
            with self.client(_uid("stranger")) as c:
                self.assertEqual(c.get(f"/daemons/nightly/runs/{run_id}/delegations").status_code, 404)
                self.assertEqual(c.get(f"/daemons/nightly/runs/{run_id}/delegations").json()["detail"], "Daemon 'nightly' not found.")

    async def test_a_run_with_no_record_answers_not_available(self):
        from api import delegations as api
        user = _uid("u")
        registry = MagicMock()
        registry.get = AsyncMock(return_value=SimpleNamespace(id="d1", name="nightly"))
        with patch.object(api, "daemon_registry", registry), self.client(user) as c:
            body = c.get("/daemons/nightly/runs/never-ran/delegations").json()
        self.assertEqual((body["record_available"], body["delegations"]), (False, []))

    def test_an_id_that_is_not_an_id_is_refused(self):
        from api import delegations as api
        for bad in ("../x", "..\\x", "a/b", "", "x" * 300, "a b", "a;b"):
            with self.subTest(bad), self.assertRaises(HTTPException) as caught:
                api._check_id(bad, "Run")
            self.assertEqual(caught.exception.status_code, 404)
        for good in ("dyn-scribe-4f3a9c1d", "3f2b8c1e-aaaa-4bbb-8ccc-1234567890ab", "call_00.x"):
            self.assertEqual(api._check_id(good, "Run"), good)

    def test_the_routes_are_registered_in_the_app(self):
        import main
        import inspect
        self.assertIn("delegations_router", inspect.getsource(main))


# ---------------------------------------------------------------------------------------------------------------------
# 7. the final checklists on the record
# ---------------------------------------------------------------------------------------------------------------------

class TestFinalChecklistsOnTheRecord(unittest.IsolatedAsyncioTestCase):

    async def run_with_lists(self):
        user, conv = _uid("u"), _uid("conv")
        parent = await make_execution(user, FakeShadow(), mode="conversational", conversation_id=conv)
        await T.set_list(parent, [{"title": "a", "status": "done"}, {"title": "b", "status": "in_progress"}, {"title": "c"}])
        parent.caller_agent_name, parent.caller_call_id = "scribe", "call-S"
        await T.set_list(parent, [{"title": "sub", "status": "done"}])
        parent.caller_agent_name, parent.caller_call_id = "orchestrator", None
        await T.finish_run(parent)
        return StreamRef.conversation(user, conv), parent

    async def test_every_list_is_recorded_in_its_final_state(self):
        ref, parent = await self.run_with_lists()
        recs = [r["canon"] for r in get_backend().iter_records(ref) if r["kind"] == "tasks"]
        by = {(c["agent"], c["parent_call_id"]): c for c in recs}
        self.assertEqual(set(by), {("orchestrator", None), ("scribe", "call-S")})
        self.assertEqual([t["status"] for t in by[("orchestrator", None)]["tasks"]], ["done", "not_finished", "not_finished"])
        self.assertTrue(all(c["final"] for c in recs))

    async def test_a_reload_shows_them_as_tasks_rows(self):
        ref, _ = await self.run_with_lists()
        rows = [r for r in view.all_messages(ref, with_notices=True) if r.type == "tasks"]
        self.assertEqual(len(rows), 2)
        main_row = next(r for r in rows if r.detail["agent"] == "orchestrator")
        self.assertEqual(main_row.content, "Checklist: 1 of 3 done, 2 not finished")
        self.assertEqual((main_row.detail["parent_call_id"], main_row.detail["final"]), (None, True))
        self.assertEqual(main_row.detail["tasks"][1]["status"], "not_finished")

    async def test_the_model_and_the_summaries_never_read_them_back(self):
        from core.record import history
        ref, _ = await self.run_with_lists()
        self.assertEqual([r for r in view.all_messages(ref) if r.type == "tasks"], [])                # not without notices
        self.assertIn("tasks", view.NOTICE_TYPES)
        msgs = history.records_to_messages(list(get_backend().iter_records(ref)), current_turn=1)
        self.assertNotIn("not_finished", str(msgs))

    async def test_a_list_the_model_cleared_is_not_recorded(self):
        user, conv = _uid("u"), _uid("conv")
        parent = await make_execution(user, FakeShadow(), mode="conversational", conversation_id=conv)
        await T.set_list(parent, [{"title": "a"}])
        await T.set_list(parent, [])
        await T.finish_run(parent)
        self.assertFalse(get_backend().exists(StreamRef.conversation(user, conv)))

    async def test_nothing_is_recorded_for_a_run_that_made_no_list(self):
        user, conv = _uid("u"), _uid("conv")
        parent = await make_execution(user, FakeShadow(), mode="conversational", conversation_id=conv)
        await T.finish_run(parent)
        self.assertFalse(get_backend().exists(StreamRef.conversation(user, conv)))

    async def test_a_record_that_cannot_be_written_never_stops_the_end_of_a_run(self):
        user = _uid("u")
        parent = await make_execution(user, FakeShadow(), mode="conversational")
        await T.set_list(parent, [{"title": "a"}])
        with patch("core.record.context.record_event", new=AsyncMock(side_effect=RuntimeError("disk full"))):
            await T.finish_run(parent)

    async def through_the_runner(self, body):
        """Run the real run_execution with an agent that makes a list and then does `body`; -> the tasks records of the conversation."""
        import core.execution.runner as mod
        from core.broker import local_broker as _broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        from core.execution.models import ConversationExecution, ExecutionStatus
        from core.types import TextChunk
        user, conv = _uid("u"), _uid("conv")
        execution = ConversationExecution(execution_id=_uid("ex"), conversation_id=conv, user_id=user, session_id="s",
                                          status=ExecutionStatus.PENDING, buffer=None)

        class Agent:
            async def call(self, messages, stream=True):
                yield TextChunk(content="working")
                await T.set_list(execution, [{"title": "a", "status": "in_progress"}])
                async for chunk in body(execution):
                    yield chunk
        reg = mod.redis_execution_registry
        bb = MagicMock()
        bb.delete = AsyncMock()
        with patch.object(reg, "mark_execution_running", new=AsyncMock()), patch.object(reg, "update_execution", new=AsyncMock()),              patch.object(reg, "heartbeat", new=AsyncMock()), patch.object(reg, "connect", new=AsyncMock()),              patch.object(reg, "mark_execution_cancelled", new=AsyncMock()), patch.object(reg, "mark_execution_finished", new=AsyncMock()),              patch.object(reg, "mark_execution_failed", new=AsyncMock()), patch.object(reg, "mark_execution_aborted", new=AsyncMock()),              patch.object(_broker, "get_shadow_buffer", return_value=LocalShadowBuffer()),              patch.object(mod, "ExecutionBlackboard", return_value=bb), patch.object(mod.ExecutionStateMachine, "assert_transition_allowed"),              patch.object(mod.event_bus, "publish"):
            try:
                await mod.run_execution(execution=execution, agent=Agent(), messages=[{"role": "user", "content": "go"}], finalizer=AsyncMock())
            except BaseException:
                pass
        return [r["canon"] for r in get_backend().iter_records(StreamRef.conversation(user, conv)) if r["kind"] == "tasks"]

    async def test_a_run_that_finishes_records_the_lists(self):
        async def finishes(execution):
            return
            yield
        recs = await self.through_the_runner(finishes)
        self.assertEqual([[t["status"] for t in c["tasks"]] for c in recs], [["not_finished"]])

    async def test_a_run_that_fails_records_the_lists(self):
        async def fails(execution):
            raise RuntimeError("the model call blew up")
            yield
        recs = await self.through_the_runner(fails)
        self.assertEqual([[t["status"] for t in c["tasks"]] for c in recs], [["not_finished"]])

    async def test_a_run_that_is_aborted_records_the_lists(self):
        import asyncio

        async def aborted(execution):
            raise asyncio.CancelledError()
            yield
        recs = await self.through_the_runner(aborted)
        self.assertEqual([[t["status"] for t in c["tasks"]] for c in recs], [["not_finished"]])

    async def test_a_cancelled_run_through_the_real_runner_records_the_lists(self):
        import core.execution.runner as mod
        from core.broker import local_broker as _broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        from core.execution.models import ConversationExecution, ExecutionStatus
        user, conv = _uid("u"), _uid("conv")
        execution = ConversationExecution(execution_id=_uid("ex"), conversation_id=conv, user_id=user, session_id="s",
                                          status=ExecutionStatus.PENDING, buffer=None)

        class Agent:
            async def call(self, messages, stream=True):
                yield SimpleNamespace(type="text", content="working")
                await T.set_list(execution, [{"title": "a", "status": "in_progress"}])
                execution.cancel_token.cancelled = True
                yield SimpleNamespace(type="text", content="more")
        reg = mod.redis_execution_registry
        bb = MagicMock()
        bb.delete = AsyncMock()
        from core.types import TextChunk

        class RealAgent:
            async def call(self, messages, stream=True):
                yield TextChunk(content="working")
                await T.set_list(execution, [{"title": "a", "status": "in_progress"}])
                execution.cancel_token.cancelled = True
                yield TextChunk(content="more")
        with patch.object(reg, "mark_execution_running", new=AsyncMock()), patch.object(reg, "update_execution", new=AsyncMock()), \
             patch.object(reg, "heartbeat", new=AsyncMock()), patch.object(reg, "connect", new=AsyncMock()), \
             patch.object(reg, "mark_execution_cancelled", new=AsyncMock()), patch.object(_broker, "get_shadow_buffer", return_value=LocalShadowBuffer()), \
             patch.object(mod, "ExecutionBlackboard", return_value=bb), patch.object(mod.ExecutionStateMachine, "assert_transition_allowed"), \
             patch.object(mod.event_bus, "publish"):
            await mod.run_execution(execution=execution, agent=RealAgent(), messages=[{"role": "user", "content": "go"}], finalizer=AsyncMock())
        recs = [r["canon"] for r in get_backend().iter_records(StreamRef.conversation(user, conv)) if r["kind"] == "tasks"]
        self.assertEqual([[t["status"] for t in c["tasks"]] for c in recs], [["not_finished"]])


if __name__ == "__main__":
    unittest.main()
