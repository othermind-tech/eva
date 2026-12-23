# tests/test_record_hooks_unit.py
"""
TR-07 phase 2: the places that feed the conversation record, now that the record IS the transcript.

No network and no real model. Real: the agent loop (AgentEngine with a scripted handler), the worker's own
``_build_agent_and_history`` (it builds the history from the record and gives the engine its writer), the test database,
the record store. What each group proves:

  1. the agent loop       model calls (reasoning, wire message, usage, provider), tool results, a failing sink ends the run
  2. the worker wiring    a full tool turn through the worker: everything is on the record, the next turn's history
                          replays the tool round
  3. background calls     the shared call helpers put a call on the running execution's record
  4. the other hooks      gates and plans, the wakeup resume, added context, subagent lanes, daemon runs

Run with:
    pytest tests/test_record_hooks_unit.py -v
"""

from __future__ import annotations

import copy
import json
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.db.models import User
from core.db.repository import DBRepo
from core.db.session import AsyncSessionLocal
from core.record import context as record_context
from core.record import layout, store, view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter
from core.types import (
    AssistantRecordChunk,
    ErrorChunk,
    ReasoningChunk,
    TextChunk,
    ToolCallChunk,
    ToolExecutionResult,
    ToolExecutionStatus,
    UsageChunk,
)


def _scripted_handler(script, seen=None):
    handler = MagicMock()
    handler.tool_classes = {}
    state = {"n": 0}

    def create_message(*args, **kwargs):
        if seen is not None:
            seen.append(copy.deepcopy(kwargs.get("messages")))
        chunks = script[min(state["n"], len(script) - 1)]
        state["n"] += 1

        async def gen():
            for c in chunks:
                yield c
        return gen()

    handler.create_message = create_message
    return handler


def _dispatcher(payload=None):
    dispatcher = MagicMock()
    dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
        status=ToolExecutionStatus.SUCCESS, output=payload or {"content": "file body"}, metadata=None))
    return dispatcher


TOOL_ROUND = [
    ReasoningChunk(content="I should read the file."),
    TextChunk(content="Let me look."),
    ToolCallChunk(tool_name="read_file", arguments={"path": "a.txt"}, call_id="c1"),
    UsageChunk(prompt_tokens=11, completion_tokens=7, total_tokens=18, provider="groq", model="served-model"),
    AssistantRecordChunk(provider="groq", model="served-model", wire={"role": "assistant", "wire": True}),
]
FINAL = [TextChunk(content="All done."), UsageChunk(prompt_tokens=20, completion_tokens=3, total_tokens=23, provider="groq", model="served-model")]


async def _run(script, sink, dispatcher=None):
    from core.agent_engine import AgentEngine
    with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler(script)):
        agent = AgentEngine(provider="prov", api_key="k", model="mod", reasoning="high",
                            dispatcher=dispatcher or _dispatcher(), record_sink=sink)
    return [c async for c in agent.call(messages=[{"role": "user", "content": "read a.txt"}], stream=True)]


def _ref(user_id, conv):
    return StreamRef.conversation(user_id, conv)


# --------------------------------------------------------------------------------------------------------
# 1. the agent loop
# --------------------------------------------------------------------------------------------------------

class TestAgentLoopRecords(unittest.IsolatedAsyncioTestCase):
    async def test_a_tool_turn_leaves_two_model_calls_and_a_tool_result_in_order(self):
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await _run([TOOL_ROUND, FINAL], w)
        recs = w.records()
        self.assertEqual([r["kind"] for r in recs], ["model_call", "tool_result", "model_call"])
        self.assertEqual([r["seq"] for r in recs], [1, 2, 3])

    async def test_the_tool_round_keeps_narration_reasoning_wire_usage_and_the_serving_model(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _run([TOOL_ROUND, FINAL], w)
        first = w.records()[0]
        self.assertEqual(first["canon"]["content"], "Let me look.")
        self.assertEqual(first["canon"]["reasoning"], "I should read the file.")
        self.assertEqual(first["canon"]["tool_calls"], [{"id": "c1", "name": "read_file", "arguments": {"path": "a.txt"}}])
        self.assertEqual(first["canon"]["usage"]["prompt_tokens"], 11)
        self.assertEqual(first["wire"], {"role": "assistant", "wire": True})
        self.assertEqual((first["provider"], first["model"]), ("groq", "served-model"))
        self.assertEqual(first["step"], 0)

    async def test_the_tool_result_is_complete_and_names_its_call(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _run([TOOL_ROUND, FINAL], w, dispatcher=_dispatcher({"content": "line\n" * 20000}))
        result = w.records()[1]
        self.assertEqual((result["canon"]["call_id"], result["canon"]["tool_name"], result["canon"]["arguments"]),
                         ("c1", "read_file", {"path": "a.txt"}))
        self.assertGreater(len(str(result["canon"]["result"])), 90000)

    async def test_the_final_answer_is_a_model_call_with_no_tool_calls(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _run([TOOL_ROUND, FINAL], w)
        last = w.records()[2]
        self.assertEqual(last["canon"]["content"], "All done.")
        self.assertNotIn("tool_calls", last["canon"])
        self.assertEqual((last["canon"]["finish"], last["step"]), ("stop", 1))

    async def test_the_last_call_remembers_the_first_that_used_tools(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _run([TOOL_ROUND, FINAL], w)
        self.assertEqual(w.first_tool_round_id, w.records()[0]["id"])

    async def test_a_sink_that_cannot_write_ends_the_run_with_an_error_instead_of_losing_history(self):
        sink = MagicMock()
        sink.model_call = AsyncMock(side_effect=RuntimeError("the conversation record could not be written: disk full"))
        sink.tool_results = AsyncMock()
        out = await _run([TOOL_ROUND, FINAL], sink)
        errors = [c for c in out if isinstance(c, ErrorChunk)]
        self.assertTrue(errors, "the run ends with an error chunk (the cause is in the log)")
        self.assertFalse([c for c in out if isinstance(c, TextChunk) and c.content == "All done."])

    async def test_no_sink_means_no_change(self):
        out = await _run([TOOL_ROUND, FINAL], None)
        self.assertIn("All done.", "".join(c.content for c in out if isinstance(c, TextChunk)))

    async def test_the_record_does_not_change_what_the_model_is_sent(self):
        seen_with, seen_without = [], []
        from core.agent_engine import AgentEngine
        for sink, seen in ((RecordWriter.for_conversation("u1", "c1"), seen_with), (None, seen_without)):
            with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler([TOOL_ROUND, FINAL], seen)):
                agent = AgentEngine(provider="prov", api_key="k", model="mod", reasoning="high",
                                    dispatcher=_dispatcher(), record_sink=sink)
            [c async for c in agent.call(messages=[{"role": "user", "content": "read a.txt"}], stream=True)]
        self.assertEqual(seen_with, seen_without)

    async def test_an_error_from_the_provider_records_nothing_for_that_call(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _run([[ErrorChunk(message="boom", provider="prov", error_type="unknown")]], w)
        self.assertEqual(w.records(), [])


# --------------------------------------------------------------------------------------------------------
# 2. the worker wiring, with the real database
# --------------------------------------------------------------------------------------------------------

class _DbCase(unittest.IsolatedAsyncioTestCase):
    async def _conversation(self, project_id=None):
        user_id = f"rec-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
            convo = await DBRepo.create_conversation(db, user_id=user_id, title="rec", project_id=project_id)
        return user_id, convo.id


class TestWorkerWiring(_DbCase):
    async def _turn(self, script, user_id, conversation_id, question="read a.txt", dispatcher=None):
        from core.execution.models import ConversationExecution
        from core.execution.worker import ExecutionWorker
        from core.tools.dynamic_registry import DynamicToolRegistry
        from core.tools.user_registry import UserToolRegistry

        await RecordWriter.for_conversation(user_id, conversation_id).user_message(question)
        execution = ConversationExecution(execution_id=f"ex-{uuid.uuid4().hex[:6]}", conversation_id=conversation_id,
                                          user_id=user_id, session_id="s", status=MagicMock(), buffer=MagicMock())
        session = {"provider": "groq", "model": "served-model", "api_key": "k", "reasoning": "high", "fallback_chain": []}
        seen = []
        with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler(script, seen)):
            async with AsyncSessionLocal() as db:
                bundle = await ExecutionWorker()._build_agent_and_history(
                    db=db, execution_id=execution.execution_id, execution=execution, conversation_id=conversation_id,
                    user_id=user_id, session_id="s", execution_mode="conversational", session=session,
                    user_tools=UserToolRegistry(default_tools=False, enabled_tools=[]), dispatcher=dispatcher or _dispatcher(),
                    dynamic_registry=DynamicToolRegistry(), augmented_system_prompt="system")
                text = []
                async for chunk in bundle.agent.call(messages=bundle.messages, stream=True):
                    if isinstance(chunk, TextChunk):
                        text.append(chunk.content)
                await bundle.finalizer({"text": "".join(text), "reasoning": None, "usage": {}, "finish_reason": "stop"})
        return bundle, seen

    async def test_a_tool_turn_is_entirely_on_the_record_and_nothing_goes_to_the_old_message_table(self):
        user_id, conv = await self._conversation()
        await self._turn([TOOL_ROUND, FINAL], user_id, conv)
        rows = view.all_messages(_ref(user_id, conv))
        self.assertEqual([r.role for r in rows], ["user", "assistant", "tool", "assistant"])

    async def test_the_final_answer_is_the_last_calls_text_only_not_the_narration_joined_on(self):
        user_id, conv = await self._conversation()
        await self._turn([TOOL_ROUND, FINAL], user_id, conv)
        rows = view.all_messages(_ref(user_id, conv))
        self.assertEqual((rows[1].content, rows[3].content), ("Let me look.", "All done."))

    async def test_the_record_keeps_what_the_old_table_never_had(self):
        user_id, conv = await self._conversation()
        await self._turn([TOOL_ROUND, FINAL], user_id, conv)
        records = RecordWriter.for_conversation(user_id, conv).records()
        self.assertEqual(records[1]["canon"]["reasoning"], "I should read the file.")
        self.assertEqual(records[1]["wire"], {"role": "assistant", "wire": True})

    async def test_the_next_turn_is_built_from_the_record_with_the_tool_round_replayed(self):
        user_id, conv = await self._conversation()
        await self._turn([TOOL_ROUND, FINAL], user_id, conv)
        bundle, seen = await self._turn([[TextChunk(content="second answer")]], user_id, conv, question="and again?")
        roles = [m["role"] for m in bundle.messages]
        self.assertEqual(roles, ["user", "assistant", "tool", "assistant", "user"])
        self.assertEqual(bundle.messages[1]["content"], "Let me look.")
        self.assertIn("file body", bundle.messages[2]["content"], "the result is replayed in full, not as a stub")
        self.assertEqual(bundle.messages[1]["_replay"]["wire"], {"role": "assistant", "wire": True})

    async def test_the_engine_is_handed_the_writer_and_the_background_writer_is_set(self):
        user_id, conv = await self._conversation()
        bundle, _ = await self._turn([FINAL], user_id, conv)
        self.assertIs(bundle.agent.record_sink, bundle.record)
        self.assertIsNotNone(record_context.get_current())

    async def test_the_cancel_rollback_anchor_is_the_first_model_call_that_used_tools(self):
        user_id, conv = await self._conversation()
        bundle, _ = await self._turn([TOOL_ROUND, FINAL], user_id, conv)
        records = bundle.record.records()
        self.assertEqual(bundle.record.first_tool_round_id, records[1]["id"])

    async def test_the_finalizer_only_captures_usage(self):
        user_id, conv = await self._conversation()
        bundle, _ = await self._turn([FINAL], user_id, conv)
        await bundle.finalizer({"text": "hello", "usage": {"prompt_tokens": 3}, "usage_total": {"prompt_tokens": 9}, "finish_reason": "stop"})
        self.assertEqual(bundle.captured_context["usage"], {"prompt_tokens": 9})
        self.assertEqual(len(bundle.record.records()), 2, "the finalizer writes nothing to the record")


# --------------------------------------------------------------------------------------------------------
# 3. background calls
# --------------------------------------------------------------------------------------------------------

class TestBackgroundCalls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.writer = RecordWriter.for_conversation("u1", "c1")
        self.token = record_context.set_current(self.writer)
        self.addCleanup(record_context.reset, self.token)

    def _patched(self, text="a summary", error=None):
        candidates = [{"provider": "groq", "model": "m1", "api_key": "k"}]
        return (
            patch("core.providers.fallback_call._resolve_candidates_or_raise", new=AsyncMock(return_value=candidates)),
            patch("core.providers.fallback_call._attempt_candidate",
                  new=AsyncMock(return_value=(text, None, None) if error is None else (None, error, "unknown"))),
        )

    async def test_call_with_full_fallback_records_the_call_with_its_purpose(self):
        from core.providers.fallback_call import call_with_full_fallback
        a, b = self._patched()
        with a, b:
            out = await call_with_full_fallback(session={}, system_prompt="sys", messages=[{"role": "user", "content": "abc"}],
                                                caller_tag="ConversationSummarizer")
        self.assertEqual(out, "a summary")
        rec = self.writer.records()[0]
        self.assertEqual((rec["kind"], rec["purpose"], rec["provider"], rec["model"]), ("model_call", "ConversationSummarizer", "groq", "m1"))
        self.assertEqual(rec["canon"], {"content": "a summary", "input_chars": 6})

    async def test_resolve_and_call_once_records_a_success(self):
        from core.providers.fallback_call import resolve_and_call_once
        a, b = self._patched("A Title")
        with a, b:
            await resolve_and_call_once(session={}, system_prompt="s", messages=[], caller_tag="TitleGenerator")
        self.assertEqual(self.writer.records()[0]["purpose"], "TitleGenerator")

    async def test_call_llm_with_fallback_records_a_success(self):
        from core.providers.fallback_call import call_llm_with_fallback
        a, b = self._patched("verified")
        with a, b:
            await call_llm_with_fallback(session={}, system_prompt="s", messages=[], caller_tag="Verifier")
        self.assertEqual(self.writer.records()[0]["purpose"], "Verifier")

    async def test_a_failed_call_is_recorded_with_its_error_and_still_raises(self):
        from core.providers.fallback_call import resolve_and_call_once
        a, b = self._patched(error="rate limited")
        with a, b:
            with self.assertRaises(RuntimeError):
                await resolve_and_call_once(session={}, system_prompt="s", messages=[], caller_tag="MemoryExtractor")
        rec = self.writer.records()[0]
        self.assertEqual(rec["purpose"], "MemoryExtractor")
        self.assertIn("rate limited", rec["canon"]["error"])

    async def test_with_no_running_execution_nothing_is_recorded_and_nothing_breaks(self):
        from core.providers.fallback_call import resolve_and_call_once
        record_context.set_current(None)
        a, b = self._patched()
        with a, b:
            self.assertEqual(await resolve_and_call_once(session={}, system_prompt="s", messages=[], caller_tag="X"), "a summary")
        self.assertFalse(list(layout.root().rglob("*.jsonl")) if layout.root().exists() else [])

    async def test_a_task_started_during_the_execution_inherits_the_writer(self):
        import asyncio
        from core.providers.fallback_call import resolve_and_call_once
        a, b = self._patched("from a task")
        with a, b:
            await asyncio.create_task(resolve_and_call_once(session={}, system_prompt="s", messages=[], caller_tag="ProjectUpdater"))
        self.assertEqual(self.writer.records()[0]["purpose"], "ProjectUpdater")

    async def test_the_prompt_itself_is_not_stored_only_its_size(self):
        from core.providers.fallback_call import resolve_and_call_once
        a, b = self._patched()
        with a, b:
            await resolve_and_call_once(session={}, system_prompt="SECRET-LOOKING-PROMPT", messages=[{"role": "user", "content": "private"}], caller_tag="X")
        text = (self.writer.folder / "0001.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("SECRET-LOOKING-PROMPT", text)
        self.assertNotIn("private", text)


# --------------------------------------------------------------------------------------------------------
# 4. the other hooks
# --------------------------------------------------------------------------------------------------------

class TestOtherHooks(_DbCase):
    async def test_a_gate_and_a_plan_are_recorded_for_a_running_execution(self):
        user_id, conv = await self._conversation()
        execution = SimpleNamespace(user_id=user_id, conversation_id=conv, execution_id="e1")
        await record_context.record_event(execution, "gate", {"gate": "tool_approval", "event": "requested", "tool_name": "shell"})
        await record_context.record_event(execution, "plan", {"event": "proposed", "plan": {"steps": [1, 2]}})
        recs = RecordWriter.for_conversation(user_id, conv).records()
        self.assertEqual([r["kind"] for r in recs], ["gate", "plan"])
        self.assertEqual(recs[0]["canon"]["execution_id"], "e1")
        self.assertEqual(recs[1]["canon"]["plan"], {"steps": [1, 2]})
        self.assertEqual(view.all_messages(_ref(user_id, conv)), [], "gates and plans are not messages")

    async def test_an_event_with_no_conversation_is_ignored(self):
        await record_context.record_event(SimpleNamespace(user_id="u", conversation_id=None, execution_id="e"), "gate", {})
        await record_context.record_event(object(), "gate", {})
        self.assertFalse(list(layout.root().rglob("*.jsonl")) if layout.root().exists() else [])

    async def test_the_approval_gate_helper_writes_a_gate_record(self):
        from core.tools.approval import _record_gate
        user_id, conv = await self._conversation()
        execution = SimpleNamespace(user_id=user_id, conversation_id=conv, execution_id="e1")
        await _record_gate(execution, {"event": "resolved", "approved": True, "tool_name": "shell"})
        rec = RecordWriter.for_conversation(user_id, conv).records()[0]
        self.assertEqual((rec["kind"], rec["canon"]["gate"], rec["canon"]["approved"]), ("gate", "tool_approval", True))

    async def test_a_wakeup_resume_records_the_wakeup_and_the_message_it_sends_and_nothing_else(self):
        from core.execution import wakeup_scheduler
        user_id, conv = await self._conversation()
        row = SimpleNamespace(id="w1", reason="check the build", watch_execution_id=None, conversation_id=conv,
                              user_id=user_id, execution_id="old-exec")
        with patch("core.execution.execution_registry.create_execution_record", new=AsyncMock(return_value=SimpleNamespace(execution_id="new-exec"))), \
             patch("core.execution.redis_registry.redis_execution_registry.enqueue_job", new=AsyncMock()):
            await wakeup_scheduler.resume_from_wakeup(row)
        recs = RecordWriter.for_conversation(user_id, conv).records()
        self.assertEqual([(r["kind"], r.get("subtype")) for r in recs], [("wakeup", None), ("user", "wakeup")])
        self.assertEqual(recs[0]["canon"]["wakeup_id"], "w1")
        rows = view.all_messages(_ref(user_id, conv))
        self.assertEqual([(r.role, r.type) for r in rows], [("user", None)])

    async def test_added_context_is_recorded_as_a_user_message_that_is_not_a_turn_and_its_id_is_the_records(self):
        from api.conversation_management import _inject_context_message
        user_id, conv = await self._conversation()
        await RecordWriter.for_conversation(user_id, conv).user_message("hello")
        async with AsyncSessionLocal() as db:
            message_id = await _inject_context_message(db, conv, "[attached: notes.txt] ...")
        recs = RecordWriter.for_conversation(user_id, conv).records()
        self.assertEqual((recs[1]["kind"], recs[1]["subtype"], recs[1]["id"]), ("user", "attachment_context", message_id))
        self.assertEqual(recs[1]["turn"], 1)
        self.assertEqual(view.get_message(_ref(user_id, conv), message_id).type, "attachment_context")

    async def test_added_context_for_a_conversation_that_does_not_exist_is_a_404(self):
        from fastapi import HTTPException
        from api.conversation_management import _inject_context_message
        async with AsyncSessionLocal() as db:
            with self.assertRaises(HTTPException) as caught:
                await _inject_context_message(db, "no-such-conversation", "x")
        self.assertEqual(caught.exception.status_code, 404)

    async def test_a_subagent_gets_its_own_lane_under_the_parents_record(self):
        user_id, conv = await self._conversation()
        await RecordWriter.for_conversation(user_id, conv).user_message("go")
        execution = SimpleNamespace(user_id=user_id, conversation_id=conv, execution_id="e1")
        lane = record_context.lane_sink(execution, "researcher")
        other = record_context.lane_sink(execution, "researcher")
        self.assertNotEqual(lane.folder, other.folder, "each invocation has its own lane")
        self.assertEqual(lane.folder.parent.name, "lanes")
        await _run([TOOL_ROUND, FINAL], lane)
        self.assertEqual([r["kind"] for r in lane.records()], ["model_call", "tool_result", "model_call"])
        self.assertEqual([r["seq"] for r in RecordWriter.for_conversation(user_id, conv).records()], [1], "the main lane is untouched")
        self.assertEqual([r.role for r in view.all_messages(_ref(user_id, conv))], ["user"], "a lane's records are not the conversation's messages")

    async def test_no_lane_without_a_conversation(self):
        self.assertIsNone(record_context.lane_sink(SimpleNamespace(user_id="u", conversation_id=None), "x"))

    async def test_a_daemon_run_through_the_engine_records_into_the_run_folder(self):
        run = RecordWriter.for_daemon_run("u1", "d1", "run-1")
        await run.user_message("the trigger", subtype="daemon_trigger")
        await _run([TOOL_ROUND, FINAL], run)
        recs = run.records()
        self.assertEqual([r["kind"] for r in recs], ["user", "model_call", "tool_result", "model_call"])
        self.assertIn("daemons", run.folder.parts)


if __name__ == "__main__":
    unittest.main()
