# tests/test_record_wiring_unit.py
"""
TR-07 phase 1 (shadow mode): the remaining wiring of the conversation record, found by mutation checks to be untested
by the other record test files.

  * the running execution's writer is only used for its own conversation
  * a model call is recorded under the model and provider that really answered
  * the forced best-effort answer at the step limit is recorded
  * the three gates (tool approval, step extension, plan approval) put their opening and closing on the record
  * a subagent (single and parallel) and a daemon run are handed their own record writer

Run with:
    pytest tests/test_record_wiring_unit.py -v
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.record import context as record_context
from core.record import layout
from core.record.recorder import RecordWriter
from core.types import AssistantRecordChunk, TextChunk, ToolCallChunk, UsageChunk

from tests.test_record_hooks_unit import FINAL, TOOL_ROUND, _dispatcher, _run, _scripted_handler  # noqa: E402


def _empty_stream():
    async def gen(*_a, **_kw):
        return
        yield  # pragma: no cover
    return gen


def _client(blpop_result):
    client = AsyncMock()
    client.blpop = AsyncMock(return_value=blpop_result)
    return client


class TestWriterForConversation(unittest.TestCase):
    def test_another_conversations_writer_is_never_reused(self):
        mine = RecordWriter.for_conversation("u1", "c1")
        token = record_context.set_current(mine)
        try:
            self.assertIs(record_context.writer_for("u1", "c1"), mine)
            other = record_context.writer_for("u1", "c2")
            self.assertIsNot(other, mine)
            self.assertEqual(other.conversation_id, "c2")
            lane = mine.lane_writer("a")
            record_context.set_current(lane)
            self.assertIsNot(record_context.writer_for("u1", "c1"), lane, "a lane writer is not the conversation's main writer")
        finally:
            record_context.reset(token)


class TestWhoAnswered(unittest.IsolatedAsyncioTestCase):
    async def _first_call(self, chunks, **engine_kwargs):
        w = RecordWriter.for_conversation("u1", "c1")
        from core.agent_engine import AgentEngine
        with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler([chunks])):
            agent = AgentEngine(provider="asked-provider", api_key="k", model="asked-model", dispatcher=_dispatcher(), record_sink=w)
        [c async for c in agent.call(messages=[{"role": "user", "content": "hi"}], stream=True)]
        return w.records()[0]

    async def test_the_usage_report_wins_over_the_record_chunk_and_the_request(self):
        rec = await self._first_call([TextChunk(content="x"),
                                      UsageChunk(provider="used-provider", model="used-model"),
                                      AssistantRecordChunk(provider="record-provider", model="record-model", wire={"a": 1})])
        self.assertEqual((rec["provider"], rec["model"]), ("used-provider", "used-model"))

    async def test_without_usage_the_record_chunk_names_who_answered(self):
        rec = await self._first_call([TextChunk(content="x"), AssistantRecordChunk(provider="record-provider", model="record-model", wire={"a": 1})])
        self.assertEqual((rec["provider"], rec["model"]), ("record-provider", "record-model"))

    async def test_without_either_the_engines_own_provider_is_used(self):
        rec = await self._first_call([TextChunk(content="x")])
        self.assertEqual((rec["provider"], rec["model"]), ("asked-provider", "asked-model"))


class TestForcedAnswer(unittest.IsolatedAsyncioTestCase):
    async def test_the_best_effort_answer_at_the_step_limit_is_recorded(self):
        w = RecordWriter.for_conversation("u1", "c1")
        round1 = [ToolCallChunk(tool_name="read_file", arguments={"path": "a"}, call_id="c1")]
        round2 = [ToolCallChunk(tool_name="read_file", arguments={"path": "b"}, call_id="c2")]       # over the limit
        forced = [TextChunk(content="Best effort."), UsageChunk(provider="p", model="m", prompt_tokens=1, completion_tokens=1, total_tokens=2)]
        from core.agent_engine import AgentEngine
        with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler([round1, round2, forced])):
            agent = AgentEngine(provider="prov", api_key="k", model="mod", dispatcher=_dispatcher(), record_sink=w, max_steps=1)
        out = [c async for c in agent.call(messages=[{"role": "user", "content": "go"}], stream=True)]
        self.assertIn("Best effort.", "".join(c.content for c in out if isinstance(c, TextChunk)))
        calls = [r for r in w.records() if r["kind"] == "model_call"]
        self.assertEqual([r.get("purpose") for r in calls], [None, "forced_answer"])
        self.assertEqual(calls[-1]["canon"]["content"], "Best effort.")


class TestGates(unittest.IsolatedAsyncioTestCase):
    def _execution(self, **extra):
        from core.execution.models import ExecutionStatus
        return SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1", status=ExecutionStatus.RUNNING,
                               cancel_token=None, **extra)

    def _gates(self):
        return [(r["canon"].get("gate"), r["canon"].get("event")) for r in RecordWriter.for_conversation("u1", "c1").records() if r["kind"] == "gate"]

    async def test_tool_approval_records_the_request_and_the_decision(self):
        from core.tools.approval import gate_approval
        with patch("core.tools.approval.redis_execution_registry.connect", new=AsyncMock(return_value=_client(["k", b"1"]))), \
             patch("core.tools.approval.redis_execution_registry.mark_execution_awaiting_approval", new=AsyncMock()), \
             patch("core.tools.approval.redis_execution_registry.mark_execution_resumed", new=AsyncMock()), \
             patch("core.tools.approval._push_approval_event_to_stream", new=AsyncMock()), \
             patch("core.tools.approval.mark_conversation_approved", new=AsyncMock()), \
             patch("core.tools.approval.ExecutionStateMachine.assert_transition_allowed"), \
             patch("core.tools.approval.event_bus.publish"):
            approved = await gate_approval(execution=self._execution(), call_id="call-1", tool_name="write_file",
                                           authority="mutating", arguments={"path": "a"}, timeout_seconds=1)
        self.assertTrue(approved)
        recs = [r for r in RecordWriter.for_conversation("u1", "c1").records() if r["kind"] == "gate"]
        self.assertEqual([r["canon"]["event"] for r in recs], ["requested", "resolved"])
        self.assertEqual(recs[0]["canon"]["tool_name"], "write_file")
        self.assertTrue(recs[1]["canon"]["approved"])
        self.assertFalse(recs[1]["canon"]["timed_out"])

    async def test_a_timed_out_approval_is_recorded_as_rejected(self):
        from core.tools.approval import gate_approval
        with patch("core.tools.approval.redis_execution_registry.connect", new=AsyncMock(return_value=_client(None))), \
             patch("core.tools.approval.redis_execution_registry.mark_execution_awaiting_approval", new=AsyncMock()), \
             patch("core.tools.approval.redis_execution_registry.mark_execution_cancelled", new=AsyncMock()), \
             patch("core.tools.approval._push_approval_event_to_stream", new=AsyncMock()), \
             patch("core.tools.approval.ExecutionStateMachine.assert_transition_allowed"), \
             patch("core.tools.approval.event_bus.publish"):
            approved = await gate_approval(execution=self._execution(), call_id="c", tool_name="shell",
                                           authority="destructive", arguments={}, timeout_seconds=1)
        self.assertFalse(approved)
        resolved = [r for r in RecordWriter.for_conversation("u1", "c1").records() if r["canon"].get("event") == "resolved"][0]
        self.assertEqual((resolved["canon"]["approved"], resolved["canon"]["timed_out"]), (False, True))

    async def test_step_extension_records_the_request_and_the_decision(self):
        from core.execution.step_extension import gate_step_extension
        with patch("core.execution.step_extension.redis_execution_registry") as registry:
            registry.connect = AsyncMock(return_value=_client(["k", "1"]))
            registry.mark_execution_awaiting_step_extension = AsyncMock()
            registry.mark_execution_resumed = AsyncMock()
            self.assertTrue(await gate_step_extension(self._execution(), steps_used=8, max_steps=8, extensions_used=0,
                                                      extensions_max=2, timeout_seconds=5))
        recs = [r for r in RecordWriter.for_conversation("u1", "c1").records() if r["kind"] == "gate"]
        self.assertEqual([(r["canon"]["gate"], r["canon"]["event"]) for r in recs], [("step_extension", "requested"), ("step_extension", "resolved")])
        self.assertEqual((recs[0]["canon"]["steps_used"], recs[0]["canon"]["max_steps"]), (8, 8))
        self.assertTrue(recs[1]["canon"]["continue"])

    async def test_plan_approval_records_the_proposal_and_the_decision(self):
        from core.execution import pev_runner
        plan = {"steps": [{"id": 1, "goal": "do it"}]}
        decision = '{"decision": "edit", "plan": {"steps": []}, "reason": null}'
        with patch.object(pev_runner, "redis_execution_registry") as registry, \
             patch.object(pev_runner, "_push_plan_approval_event", new=AsyncMock()), \
             patch.object(pev_runner.ExecutionStateMachine, "assert_transition_allowed"):
            registry.connect = AsyncMock(return_value=_client(["k", decision]))
            registry.mark_execution_awaiting_plan_approval = AsyncMock()
            result = await pev_runner._gate_plan_approval(self._execution(), plan, timeout_seconds=5)
        self.assertEqual(result.decision, "edit")
        recs = [r for r in RecordWriter.for_conversation("u1", "c1").records() if r["kind"] == "plan"]
        self.assertEqual([r["canon"]["event"] for r in recs], ["proposed", "decided"])
        self.assertEqual(recs[0]["canon"]["plan"], plan)
        self.assertEqual((recs[1]["canon"]["decision"], recs[1]["canon"]["plan"]), ("edit", {"steps": []}))


@pytest.mark.usefixtures("stored_provider_keys")
class TestEnginesAreHandedAWriter(unittest.IsolatedAsyncioTestCase):
    def _session(self):
        return {"provider": "groq", "model": "m", "api_key": "k", "fallback_chain": []}

    async def test_a_subagent_gets_its_own_lane(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        tool = DefaultToolRegistry.all()["delegate_to_agent"]()
        execution = MagicMock(user_id="u1", execution_id="e1", conversation_id="c1", parent_project_id=None, shadow=None)
        tool.execution = execution
        registry = MagicMock()
        registry.get = AsyncMock(return_value=None)
        agent = MagicMock()
        agent.call = MagicMock(return_value=_empty_stream()())
        with patch("config.settings.get_user_session", return_value=self._session()), \
             patch("core.agents.registry.subagent_registry", registry), \
             patch("core.agent_engine.AgentEngine", return_value=agent) as engine, \
             patch("core.event_bus.event_bus.publish"):
            await tool.run({"agent_name": "helper", "task": "do x"})
        sink = engine.call_args.kwargs["record_sink"]
        self.assertIsInstance(sink, RecordWriter)
        self.assertIn("helper", sink.lane)
        self.assertEqual(sink.folder.parent.name, "lanes")
        self.assertEqual(sink.folder.parent.parent, layout.conversation_folder("u1", "c1"))

    async def test_parallel_subagents_each_get_a_lane(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        tool = DefaultToolRegistry.all()["parallel_delegate"]()
        execution = MagicMock(user_id="u1", execution_id="e1", conversation_id="c1", shadow=None, blackboard=None, cancel_token=None)
        tool.execution = execution
        registry = MagicMock()
        registry.get = AsyncMock(return_value=None)
        agent = MagicMock()
        agent.call = MagicMock(side_effect=lambda *a, **k: _empty_stream()())
        with patch("config.settings.get_user_session", return_value=self._session()), \
             patch("core.agents.registry.subagent_registry", registry), \
             patch("core.agent_engine.AgentEngine", return_value=agent) as engine:
            await tool.run({"tasks": [{"agent_name": "one", "task": "a"}, {"agent_name": "two", "task": "b"}]})
        sinks = [c.kwargs["record_sink"] for c in engine.call_args_list]
        self.assertEqual(len(sinks), 2)
        self.assertTrue(all(isinstance(s, RecordWriter) and s.folder.parent.name == "lanes" for s in sinks))
        self.assertNotEqual(sinks[0].folder, sinks[1].folder)

    async def test_a_daemon_run_gets_a_writer_for_its_own_folder_and_records_its_trigger(self):
        from core.daemons.runner import run_daemon
        from core.execution.redis_registry import redis_execution_registry as broker
        daemon = MagicMock(id="d1", user_id="u1", provider=None, model=None, trigger_message="Wake up and check", system_prompt=None,
                           project_id=None, tools=[], max_steps=5, description="d")
        daemon.name = "watcher"
        agent = MagicMock()
        agent.call = MagicMock(return_value=_empty_stream()())
        mock_db = AsyncMock()
        with patch("core.execution.redis_registry.redis_execution_registry") as redis, \
             patch("core.db.session.AsyncSessionLocal") as session_local, \
             patch("core.db.repository.ExecutionMetricsRepo") as metrics, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch.object(broker, "connect", new=AsyncMock()), \
             patch("config.settings.get_user_session", return_value=self._session()), \
             patch("core.agent_engine.AgentEngine", return_value=agent) as engine, \
             patch("core.events_publisher.publish_user_event", new=AsyncMock()):
            for name in ("create_execution", "mark_execution_running", "mark_execution_finished", "mark_execution_failed"):
                setattr(redis, name, AsyncMock())
            session_local.return_value.__aenter__ = AsyncMock(return_value=mock_db)
            session_local.return_value.__aexit__ = AsyncMock(return_value=False)
            metrics.upsert = AsyncMock()
            metrics.purge_old_daemon_runs = AsyncMock()
            await run_daemon(daemon=daemon, execution_id="run-1")
        sink = engine.call_args.kwargs["record_sink"]
        self.assertEqual(sink.folder, layout.daemon_run_folder("u1", "d1", "run-1"))
        recs = sink.records()
        self.assertEqual([(r["kind"], r["subtype"], r["canon"]["content"]) for r in recs], [("user", "daemon_trigger", "Wake up and check")])

    async def test_the_daemons_writer_is_released_when_the_run_ends(self):
        before = record_context.get_current()
        await self.test_a_daemon_run_gets_a_writer_for_its_own_folder_and_records_its_trigger()
        self.assertIs(record_context.get_current(), before)


if __name__ == "__main__":
    unittest.main()
