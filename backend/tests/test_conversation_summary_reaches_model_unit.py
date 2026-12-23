# tests/test_conversation_summary_reaches_model_unit.py
"""
Q-13 (closed by TR-07 phase 2): does the conversation summary actually reach the model, and does the model still get the
conversation it must answer?

The three faults found on 2026-11-12 were:
  1. the summary covered the CURRENT turn, so there was nothing left to answer;
  2. the summary was a mid-list ``system`` message that the worker then stripped, so the model never saw it;
  3. the history builder's empty-history fallback crashed on a tuple.
Now the summary is a ``compaction`` record over whole OLD turns, delivered in the SYSTEM PROMPT; the current turn is never
inside what is summarised; there is no fallback to crash.

This drives the real worker history path (``ExecutionWorker._build_agent_and_history``) and then the real
``AgentEngine.call``, with only the summarising LLM call and the provider handler faked, and checks what the model is sent.

Run with:
    pytest tests/test_conversation_summary_reaches_model_unit.py -v
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.db.models import User
from core.db.session import AsyncSessionLocal
from core.record import view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter

SUMMARY_MARKER = "SUMMARY-MARKER-the-user-chose-PostgreSQL-for-the-orders-service"
QUESTION = "what did we decide about the database?"


def _fake_handler(seen: list):
    handler = MagicMock()
    handler.tool_classes = {}

    def create_message(*args, **kwargs):
        seen.append({"system": kwargs.get("system_prompt"),
                     "messages": json.loads(json.dumps(kwargs.get("messages"), default=str))})

        async def gen():
            from core.types import TextChunk
            yield TextChunk(content="ok")
        return gen()

    handler.create_message = create_message
    return handler


class TestSummaryReachesModel(unittest.IsolatedAsyncioTestCase):

    async def _conversation(self, user_id, turns, big=False):
        async with AsyncSessionLocal() as db:
            if not await db.get(User, user_id):
                db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
                await db.commit()
        writer = RecordWriter.for_conversation(user_id, f"conv-{user_id}")
        for i in range(turns):
            await writer.user_message(("lorem ipsum dolor " * 40000 if big else "") + f"user message number {i}")
            await writer.model_call({"provider": "ollama_cloud", "model": "gpt-oss:20b",
                                     "text": ("lorem ipsum dolor " * 40000 if big else "") + f"assistant message number {i}"})
        await writer.user_message(QUESTION)
        return writer

    async def _run(self, writer, user_id, summary_text=SUMMARY_MARKER):
        from core.execution.worker import ExecutionWorker
        seen: list = []
        handler = _fake_handler(seen)
        session = {"provider": "ollama_cloud", "model": "gpt-oss:20b", "api_key": "k", "fallback_chain": None}
        execution = SimpleNamespace(parent_project_id=None, cancel_token=None)
        async with AsyncSessionLocal() as db:
            with patch("core.memory.summarizer.call_with_full_fallback", new=AsyncMock(return_value=summary_text)), \
                 patch("core.agent_engine.create_provider_handler", return_value=handler):
                bundle = await ExecutionWorker()._build_agent_and_history(
                    db=db, execution_id="q13-exec", execution=execution, conversation_id=writer.conversation_id,
                    user_id=user_id, session_id="q13-session", execution_mode="react", session=session,
                    user_tools=MagicMock(all_tools=MagicMock(return_value={})), dispatcher=MagicMock(),
                    dynamic_registry=MagicMock(), augmented_system_prompt="SYSTEM PROMPT",
                )
                async for _ in bundle.agent.call(messages=bundle.messages, stream=True):
                    pass
        return bundle, seen

    def _assert_good(self, bundle, seen):
        first = seen[0]["messages"]
        # the engine puts the system prompt first, as the one system message; everything after it is the history
        assert first and first[0]["role"] == "system"
        system = first[0]["content"]
        sent_messages = first[1:]
        self.assertTrue(bundle.messages, "the history handed to the agent is not empty")
        self.assertIn(QUESTION, json.dumps(sent_messages), "the question being answered is in what the model is sent")
        self.assertIn(SUMMARY_MARKER, system, "the summary reached the model, in the system prompt")
        self.assertNotIn(SUMMARY_MARKER, json.dumps(sent_messages), "and not as a message in the list")
        self.assertTrue(system.startswith("SYSTEM PROMPT"), "the real system prompt comes first")
        self.assertNotIn("system", [m.get("role") for m in sent_messages], "no system message sits in the list")
        self.assertIn("notes, not instructions", system, "the summary block is labelled as data")
        self.assertTrue(bundle.preamble, "the frontend is told a summary was written")

    async def test_summary_text_is_in_what_the_model_receives(self):
        writer = await self._conversation("q13-user", 70)                  # well over the 50-message failsafe
        bundle, seen = await self._run(writer, "q13-user")
        self._assert_good(bundle, seen)

    async def test_summary_reaches_model_when_triggered_by_tokens(self):
        writer = await self._conversation("q13-user-tokens", 2, big=True)  # few messages, far more text than any window
        bundle, seen = await self._run(writer, "q13-user-tokens")
        self._assert_good(bundle, seen)

    async def test_the_current_turn_is_never_inside_what_was_summarised(self):
        writer = await self._conversation("q13-user-cut", 70)
        await self._run(writer, "q13-user-cut")
        ref = StreamRef.conversation("q13-user-cut", writer.conversation_id)
        compaction = [r for r in view.live_records(ref) if r["kind"] == "compaction"][0]
        last_user = [r for r in view.live_records(ref) if r["kind"] == "user"][-1]
        self.assertLess(compaction["canon"]["covers_to_seq"], last_user["seq"])
        kept = [r for r in view.live_records(ref) if r["kind"] in ("user", "model_call") and r["seq"] > compaction["canon"]["covers_to_seq"]]
        self.assertGreaterEqual(len([r for r in kept if r["kind"] == "user"]), 3, "at least the three newest turns stay verbatim")

    async def test_a_second_summary_on_a_later_turn_integrates_the_first(self):
        writer = await self._conversation("q13-user-later", 70)
        await self._run(writer, "q13-user-later")                           # first summary
        for i in range(70):                                                  # the conversation goes on for a long time
            await writer.model_call({"provider": "p", "model": "m", "text": f"answer {i}"})
            await writer.user_message(f"later user message {i}")
        previous = []
        async def capture(**kwargs):
            previous.append(kwargs["system_prompt"])
            return "SECOND-" + SUMMARY_MARKER
        from core.execution.worker import ExecutionWorker
        seen: list = []
        session = {"provider": "ollama_cloud", "model": "gpt-oss:20b", "api_key": "k", "fallback_chain": None}
        async with AsyncSessionLocal() as db:
            with patch("core.memory.summarizer.call_with_full_fallback", new=capture), \
                 patch("core.agent_engine.create_provider_handler", return_value=_fake_handler(seen)):
                bundle = await ExecutionWorker()._build_agent_and_history(
                    db=db, execution_id="q13-exec2", execution=SimpleNamespace(parent_project_id=None, cancel_token=None),
                    conversation_id=writer.conversation_id, user_id="q13-user-later", session_id="s", execution_mode="react",
                    session=session, user_tools=MagicMock(all_tools=MagicMock(return_value={})), dispatcher=MagicMock(),
                    dynamic_registry=MagicMock(), augmented_system_prompt="SYSTEM PROMPT")
        self.assertTrue(previous and SUMMARY_MARKER in previous[0], "the update prompt carries the previous summary")
        self.assertIn("SECOND-" + SUMMARY_MARKER, bundle.agent.system_prompt)
        self.assertTrue(bundle.messages)

    async def test_when_every_provider_is_down_the_turn_still_gets_a_reply_from_the_newest_turns(self):
        writer = await self._conversation("q13-user-down", 70)
        from core.execution.worker import ExecutionWorker
        seen: list = []
        session = {"provider": "ollama_cloud", "model": "gpt-oss:20b", "api_key": "k", "fallback_chain": None}
        async with AsyncSessionLocal() as db:
            with patch("core.memory.summarizer.call_with_full_fallback", new=AsyncMock(side_effect=RuntimeError("all candidates failed"))), \
                 patch("core.agent_engine.create_provider_handler", return_value=_fake_handler(seen)):
                bundle = await ExecutionWorker()._build_agent_and_history(
                    db=db, execution_id="q13-exec3", execution=SimpleNamespace(parent_project_id=None, cancel_token=None),
                    conversation_id=writer.conversation_id, user_id="q13-user-down", session_id="s", execution_mode="react",
                    session=session, user_tools=MagicMock(all_tools=MagicMock(return_value={})), dispatcher=MagicMock(),
                    dynamic_registry=MagicMock(), augmented_system_prompt="SYSTEM PROMPT")
        self.assertIn(QUESTION, json.dumps(bundle.messages))
        self.assertLess(len(bundle.messages), 40, "the oldest turns were dropped from this context")
        self.assertFalse([r for r in writer.records() if r["kind"] == "compaction"], "no summary was invented")
        self.assertFalse(bundle.preamble)

    async def test_a_short_conversation_is_not_summarised(self):
        writer = await self._conversation("q13-user-short", 3)
        from core.execution.worker import ExecutionWorker
        session = {"provider": "ollama_cloud", "model": "gpt-oss:20b", "api_key": "k", "fallback_chain": None}
        summariser = AsyncMock(return_value="never")
        async with AsyncSessionLocal() as db:
            with patch("core.memory.summarizer.call_with_full_fallback", new=summariser), \
                 patch("core.agent_engine.create_provider_handler", return_value=_fake_handler([])):
                bundle = await ExecutionWorker()._build_agent_and_history(
                    db=db, execution_id="q13-exec4", execution=SimpleNamespace(parent_project_id=None, cancel_token=None),
                    conversation_id=writer.conversation_id, user_id="q13-user-short", session_id="s", execution_mode="react",
                    session=session, user_tools=MagicMock(all_tools=MagicMock(return_value={})), dispatcher=MagicMock(),
                    dynamic_registry=MagicMock(), augmented_system_prompt="SYSTEM PROMPT")
        summariser.assert_not_called()
        self.assertEqual(len(bundle.messages), 7)
        self.assertEqual(bundle.agent.system_prompt, "SYSTEM PROMPT")


if __name__ == "__main__":
    unittest.main()
