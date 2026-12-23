# tests/test_step_limit_mode_unit.py
"""
"Keep going": a task can pass its step limit without asking (2026-12-15).

The step-extension question ("allow more steps?") stopped long research runs again and again (the "Greeting" gold-rate run was asked
twice and then had nothing left for the step that writes the report). Two ways to take the limit off, both with a safety ceiling:
  * a saved setting, ``step_limit_mode``: "ask" (default) or "keep_going", stored in user_preferences (migration 0032) and carried
    like ``max_step_extensions`` (POST /set-session, GET /session, hydration);
  * a third answer at the question, "Keep going for this task": ``POST /executions/{id}/extend`` with ``keep_going: true``; the gate
    marks the run (``execution.step_limit_keep_going``), which lasts until the task ends and is never stored.
With either, the engine passes the limit without asking and without using up the allowance of asked extensions, up to
``STEP_LIMIT_HARD_CEILING`` tool calls in the task (default 300); past it, or for a daemon, nothing changes: it asks as before.

Run with:
    pytest tests/test_step_limit_mode_unit.py -v
"""

from __future__ import annotations

import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.types import AssistantRecordChunk, TextChunk, ToolCallChunk

from tests.test_step_extension_resume_unit import FINAL, FORCED, Harness, _round_of_two, _unanswered, _wire

BACKEND = pathlib.Path(__file__).resolve().parent.parent


def _db():
    mock_db = AsyncMock()
    local = MagicMock()
    local.return_value.__aenter__ = AsyncMock(return_value=mock_db)
    local.return_value.__aexit__ = AsyncMock(return_value=False)
    return local


class TestTheSetting(unittest.IsolatedAsyncioTestCase):

    def test_anything_but_the_two_values_means_ask(self):
        from config.settings import normalise_step_limit_mode as n
        self.assertEqual([n("ask"), n("keep_going")], ["ask", "keep_going"])
        for bad in (None, "", "KEEP_GOING", "unlimited", 3, "keep going"):
            self.assertEqual(n(bad), "ask")

    def test_the_default_is_ask_everywhere(self):
        from api.schemas.responses import SessionUpdateResponse
        from config.settings import DEFAULT_SESSION, get_user_session
        from core.db.models import UserPreference
        self.assertEqual(DEFAULT_SESSION["step_limit_mode"], "ask")
        self.assertEqual(get_user_session("nobody-xyz")["step_limit_mode"], "ask")
        self.assertEqual(UserPreference.__table__.c.step_limit_mode.server_default.arg, "ask")
        resp = SessionUpdateResponse(status="ok", provider="p", model="m", reasoning=None, tools_enabled=[], system_prompt="",
                                     fallback_chain=[], tool_approval_mode="auto", allowed_authorities="read_only", agent_mode="auto")
        self.assertEqual(resp.step_limit_mode, "ask")

    async def _set(self, uid, **body):
        from api.schemas.requests import SessionRequest
        from api.session import set_session
        with patch("api.session.is_provider_key_configured", return_value=True), patch("api.session.get_model", return_value=None), \
             patch("api.session.AsyncSessionLocal", _db()), \
             patch("api.session.DBRepo.upsert_user_preferences", new=AsyncMock()) as upsert, \
             patch("api.session.set_user_session") as stored:
            out = await set_session(SessionRequest(provider="ollama_cloud", model="gpt-oss:20b", **body), auth={"user_id": uid})
        return out, upsert.call_args.args[2], stored.call_args.kwargs

    async def test_keep_going_is_saved_and_returned(self):
        out, db_row, session = await self._set("u-kg", step_limit_mode="keep_going")
        self.assertEqual((out["step_limit_mode"], db_row["step_limit_mode"], session["step_limit_mode"]), ("keep_going",) * 3)

    async def test_a_client_that_does_not_send_it_keeps_the_stored_choice(self):
        from config.settings import set_user_session
        set_user_session("u-keep", provider="p", model="m", step_limit_mode="keep_going")
        out, db_row, session = await self._set("u-keep")
        self.assertEqual((out["step_limit_mode"], db_row["step_limit_mode"], session["step_limit_mode"]), ("keep_going",) * 3)

    async def test_nothing_stored_and_nothing_sent_is_ask(self):
        out, db_row, _ = await self._set("u-fresh")
        self.assertEqual((out["step_limit_mode"], db_row["step_limit_mode"]), ("ask", "ask"))

    async def test_an_invalid_value_is_ask_not_an_error(self):
        out, db_row, _ = await self._set("u-bad", step_limit_mode="forever")
        self.assertEqual((out["step_limit_mode"], db_row["step_limit_mode"]), ("ask", "ask"))

    async def test_get_session_reflects_it(self):
        from api.session import get_session
        from config.settings import set_user_session
        set_user_session("u-get", provider="openai", model="gpt-4", step_limit_mode="keep_going")
        self.assertEqual((await get_session(auth={"user_id": "u-get"})).step_limit_mode, "keep_going")

    def test_it_survives_a_restart_through_hydration(self):
        from core.auth.hydration import build_prefs_dict
        from core.db.models import UserPreference
        self.assertEqual(build_prefs_dict(UserPreference(user_id="u", provider="p", model="m", step_limit_mode="keep_going"))["step_limit_mode"], "keep_going")
        self.assertEqual(build_prefs_dict(UserPreference(user_id="u", provider="p", model="m", step_limit_mode="junk"))["step_limit_mode"], "ask")
        self.assertEqual(build_prefs_dict(UserPreference(user_id="u", provider="p", model="m"))["step_limit_mode"], "ask")

    def test_loading_the_stored_row_into_the_session(self):
        from config.settings import get_user_session, hydrate_user_session_from_db
        hydrate_user_session_from_db("u-hydrate", {"provider": "p", "model": "m", "step_limit_mode": "keep_going"})
        self.assertEqual(get_user_session("u-hydrate")["step_limit_mode"], "keep_going")
        hydrate_user_session_from_db("u-hydrate2", {"provider": "p", "model": "m"})
        self.assertEqual(get_user_session("u-hydrate2")["step_limit_mode"], "ask")

    def test_the_migration_adds_the_column_after_0031(self):
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        cfg = Config(str(BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND / "alembic"))
        rev = ScriptDirectory.from_config(cfg).get_revision("0032")
        self.assertEqual(rev.down_revision, "0031")
        text = (BACKEND / "alembic" / "versions" / "0032_step_limit_mode.py").read_text(encoding="utf-8")
        self.assertIn("server_default='ask'", text)
        self.assertIn("drop_column('step_limit_mode')", text)


class TestTheQuestionsThirdAnswer(unittest.IsolatedAsyncioTestCase):

    def _client(self, decision):
        client = AsyncMock()
        client.blpop = AsyncMock(return_value=["k", decision])
        return client

    async def _gate(self, decision, **gate_kw):
        from core.execution.models import ExecutionStatus
        from core.execution.step_extension import gate_step_extension
        from core.record.recorder import RecordWriter
        tag = decision + ("-ceiling" if gate_kw.get("at_ceiling") else "")
        execution = SimpleNamespace(execution_id="e1", conversation_id="c-gate-" + tag, user_id="u1", status=ExecutionStatus.RUNNING,
                                    cancel_token=SimpleNamespace(cancelled=False))
        self.published = []

        async def fake_publish(execution, event_type, **kw):
            self.published.append((event_type, kw))

        with patch("core.execution.step_extension.redis_execution_registry") as registry, \
             patch("core.tools.approval._publish_gate_event", new=fake_publish):
            registry.connect = AsyncMock(return_value=self._client(decision))
            registry.mark_execution_awaiting_step_extension = AsyncMock()
            registry.mark_execution_resumed = AsyncMock()
            result = await gate_step_extension(execution, steps_used=15, max_steps=15, extensions_used=0, extensions_max=2, timeout_seconds=5,
                                               **gate_kw)
        records = RecordWriter.for_conversation("u1", execution.conversation_id).records()
        self.requested = [r for r in records if r["kind"] == "gate" and r["canon"].get("event") == "requested"][0]["canon"]
        resolved = [r for r in records if r["kind"] == "gate" and r["canon"].get("event") == "resolved"][0]["canon"]
        return result, execution, resolved

    async def test_the_question_says_when_it_is_the_ceiling(self):
        await self._gate("1", at_ceiling=True, tool_calls_total=300, tool_call_ceiling=300)
        asked = [kw for t, kw in self.published if t == "execution.awaiting_step_extension"][0]
        self.assertIs(asked["ceiling"], True)
        self.assertEqual((asked["tool_calls_total"], asked["tool_call_ceiling"]), (300, 300))
        self.assertEqual((self.requested["ceiling"], self.requested["tool_calls_total"], self.requested["tool_call_ceiling"]), (True, 300, 300))

    async def test_an_ordinary_question_says_it_is_not_the_ceiling(self):
        await self._gate("1", tool_calls_total=15, tool_call_ceiling=300)
        asked = [kw for t, kw in self.published if t == "execution.awaiting_step_extension"][0]
        self.assertIs(asked["ceiling"], False)
        self.assertEqual((asked["tool_calls_total"], asked["tool_call_ceiling"]), (15, 300))
        self.assertNotIn("ceiling", self.requested)

    async def test_the_stream_event_carries_the_same_fields(self):
        from core.broker import local_broker
        from core.execution.step_extension import _push_step_limit_reached_event
        for kw, flag in (({"at_ceiling": True, "tool_calls_total": 300, "tool_call_ceiling": 300}, True), ({}, False)):
            with self.subTest(flag=flag):
                await _push_step_limit_reached_event("e-push-%s" % flag, "tok", 15, 15, 0, 2, **kw)
                chunk = [e for e in local_broker.get_shadow_buffer("e-push-%s" % flag).chunks_from(0) if e.get("type") == "step_limit_reached"][-1]
                self.assertIs(chunk["ceiling"], flag)
                self.assertEqual(chunk["tool_calls_total"], kw.get("tool_calls_total", 0))

    async def test_yes_with_keep_going_at_the_ceiling_buys_another_ceiling(self):
        result, execution, _ = await self._gate("2", at_ceiling=True, tool_calls_total=300, tool_call_ceiling=300)
        self.assertTrue(result)
        self.assertEqual(execution.step_limit_ceiling_renewals, 1)

    async def test_plain_allow_more_at_the_ceiling_does_not_move_it(self):
        result, execution, _ = await self._gate("1", at_ceiling=True, tool_calls_total=300, tool_call_ceiling=300)
        self.assertTrue(result)
        self.assertFalse(getattr(execution, "step_limit_ceiling_renewals", 0))

    async def test_keep_going_away_from_the_ceiling_does_not_move_it(self):
        _, execution, _ = await self._gate("2")
        self.assertFalse(getattr(execution, "step_limit_ceiling_renewals", 0))

    async def test_stop_at_the_ceiling_moves_nothing(self):
        result, execution, _ = await self._gate("0", at_ceiling=True, tool_calls_total=300, tool_call_ceiling=300)
        self.assertFalse(result)
        self.assertFalse(getattr(execution, "step_limit_ceiling_renewals", 0))

    async def test_allow_more_does_not_mark_the_run(self):
        result, execution, resolved = await self._gate("1")
        self.assertTrue(result)
        self.assertFalse(getattr(execution, "step_limit_keep_going", False))
        self.assertNotIn("keep_going", resolved)

    async def test_keep_going_continues_and_marks_the_run(self):
        result, execution, resolved = await self._gate("2")
        self.assertTrue(result)
        self.assertIs(execution.step_limit_keep_going, True)
        self.assertTrue(resolved["keep_going"])

    async def test_stop_marks_nothing(self):
        result, execution, resolved = await self._gate("0")
        self.assertFalse(result)
        self.assertFalse(getattr(execution, "step_limit_keep_going", False))

    async def test_the_answer_is_pushed_as_two_only_with_continue(self):
        from core.execution.step_extension import resolve_step_extension
        for continue_, keep_going, pushed in ((True, True, "2"), (True, False, "1"), (False, True, "0"), (False, False, "0")):
            with self.subTest(continue_=continue_, keep_going=keep_going):
                client = AsyncMock()
                client.exists = AsyncMock(return_value=1)
                with patch("core.execution.step_extension.redis_execution_registry") as registry:
                    registry.connect = AsyncMock(return_value=client)
                    self.assertTrue(await resolve_step_extension("tok", continue_, keep_going))
                self.assertEqual(client.rpush.await_args.args[1], pushed)

    async def test_the_endpoint_passes_the_third_answer_on(self):
        from api.approval import StepExtensionRequest, resolve_step_extension_decision
        for body, expect in (({"decision": "continue", "keep_going": True}, (True, True)),
                             ({"decision": "continue"}, (True, False)),
                             ({"decision": "stop", "keep_going": True}, (False, False))):
            with self.subTest(body=body), patch("api.approval._verify_execution_owner", new=AsyncMock()), \
                 patch("api.approval.resolve_step_extension", new=AsyncMock(return_value=True)) as resolve:
                out = await resolve_step_extension_decision("e1", StepExtensionRequest(step_extension_token="t", **body), auth={"user_id": "u1"})
            self.assertEqual(out["keep_going"], expect[1])
            self.assertEqual(resolve.await_args.kwargs["continue_"], expect[0])
            self.assertEqual(bool(resolve.await_args.kwargs["keep_going"]) and expect[0], expect[1])


class KeepGoing(Harness):
    """Same harness as the resume tests, with the saved setting and the gate's third answer."""

    async def run_kg(self, script, *, mode="ask", max_extensions=2, gate=True, gate_keeps_going=False, exec_flag=False,
                     ceiling=300, max_steps=1, execution_mode="conversational", renewals=0):
        from config import settings
        from core.agent_engine import AgentEngine
        from core.execution.models import ExecutionStatus
        from tests.test_record_hooks_unit import _dispatcher, _scripted_handler

        seen: list = []
        self.dispatcher = _dispatcher()
        with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler(script, seen)):
            agent = AgentEngine(provider="deepseek", api_key="k", model="m", dispatcher=self.dispatcher, max_steps=max_steps)
        self.execution = SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1", status=ExecutionStatus.RUNNING,
                                         cancel_token=SimpleNamespace(cancelled=False), execution_mode=execution_mode)
        if exec_flag:
            self.execution.step_limit_keep_going = True
        if renewals:
            self.execution.step_limit_ceiling_renewals = renewals
        agent.execution = self.execution
        self.gate_calls: list = []

        async def fake_gate(execution, **kw):
            self.gate_calls.append(kw)
            execution.status = ExecutionStatus.AWAITING_STEP_EXTENSION
            if gate_keeps_going and gate:                                  # what the real gate does (tested above)
                execution.step_limit_keep_going = True
                if kw.get("at_ceiling"):
                    execution.step_limit_ceiling_renewals = getattr(execution, "step_limit_ceiling_renewals", 0) + 1
            return gate

        with patch("core.agent_engine.get_user_session", return_value={"max_step_extensions": max_extensions, "step_limit_mode": mode}), \
             patch("core.execution.step_extension.gate_step_extension", new=fake_gate), \
             patch.object(settings, "STEP_LIMIT_HARD_CEILING", ceiling):
            self.out = [c async for c in agent.call(messages=[{"role": "user", "content": "go"}], stream=True)]
        self.seen, self.agent = seen, agent


def _round(*names):
    calls = [ToolCallChunk(tool_name="read_file", arguments={"path": f"{n}.txt"}, call_id=n) for n in names]
    return calls + [AssistantRecordChunk(provider="deepseek", model="m", wire=_wire(*names))]


class TestKeepGoingSetting(KeepGoing):
    async def test_the_limit_is_passed_without_asking(self):
        await self.run_kg([_round_of_two(), FINAL], mode="keep_going")
        self.assertEqual(self.gate_calls, [])
        self.assertEqual(self.dispatcher.execute_tool.await_count, 2)               # the call that hit the limit ran
        self.assertEqual(_unanswered(self.seen[1]), [])
        self.assertEqual(len(self.seen), 2)                                        # no forced answer
        self.assertIn("Report done.", self.text())

    async def test_it_does_not_use_up_the_asked_extensions(self):
        await self.run_kg([_round_of_two(), FINAL], mode="keep_going")
        self.assertEqual(self.agent._step_extensions_used, 0)

    async def test_it_works_even_when_the_allowance_of_questions_is_zero(self):
        await self.run_kg([_round_of_two(), FINAL], mode="keep_going", max_extensions=0)
        self.assertEqual(self.gate_calls, [])
        self.assertEqual(self.dispatcher.execute_tool.await_count, 2)

    async def test_ask_is_the_default_and_still_asks(self):
        await self.run_kg([_round_of_two(), FINAL], mode="ask")
        self.assertEqual(len(self.gate_calls), 1)

    async def test_the_limit_is_passed_again_each_time_it_is_reached(self):
        await self.run_kg([_round("c1", "c2", "c3", "c4", "c5"), FINAL], mode="keep_going")
        self.assertEqual(self.gate_calls, [])
        self.assertEqual(self.dispatcher.execute_tool.await_count, 5)

    async def test_the_budget_starts_again_each_time_the_limit_is_passed(self):
        # a limit of 2 and five calls: the limit is reached at c3 (calls 1 and 2 were the budget) and again at c5; with a budget that did
        # not restart it would be reached at c3, c4 and c5
        with self.assertLogs("core.agent_engine", level="INFO") as logs:
            await self.run_kg([_round("c1", "c2", "c3", "c4", "c5"), FINAL], mode="keep_going", max_steps=2)
        passes = [m for m in logs.output if "Step limit passed without asking" in m]
        self.assertEqual(len(passes), 2)
        self.assertEqual(self.dispatcher.execute_tool.await_count, 5)

    async def test_a_daemon_is_never_kept_going(self):
        await self.run_kg([_round_of_two(), FORCED], mode="keep_going", execution_mode="daemon")
        self.assertEqual(self.gate_calls, [])
        self.assertIn("Best effort.", self.text())
        self.assertEqual(self.dispatcher.execute_tool.await_count, 0)


class TestKeepGoingForThisTask(KeepGoing):
    async def test_the_third_answer_stops_the_question_for_the_rest_of_the_task(self):
        # round 1 hits the limit: asked once, answered "keep going"; round 2 hits it again: not asked
        await self.run_kg([_round("c1", "c2"), _round("c3", "c4"), FINAL], gate_keeps_going=True)
        self.assertEqual(len(self.gate_calls), 1)
        self.assertEqual(self.dispatcher.execute_tool.await_count, 4)
        self.assertEqual(_unanswered(self.seen[-1]), [])

    async def test_plain_allow_more_asks_again_at_the_next_limit(self):
        await self.run_kg([_round("c1", "c2"), _round("c3", "c4"), FINAL], gate_keeps_going=False)
        self.assertEqual(len(self.gate_calls), 2)

    async def test_the_flag_on_the_run_is_enough_without_the_saved_setting(self):
        await self.run_kg([_round_of_two(), FINAL], mode="ask", exec_flag=True)
        self.assertEqual(self.gate_calls, [])

    async def test_declining_marks_nothing_and_the_next_task_asks_again(self):
        await self.run_kg([_round_of_two(), FORCED], gate=False)
        self.assertFalse(getattr(self.execution, "step_limit_keep_going", False))


class TestTheSafetyCeiling(KeepGoing):
    async def test_past_the_ceiling_it_asks_as_usual(self):
        # ceiling 3: c1, c2 and c3 are passed without asking; at c4 the task has made 3 calls, so the question comes
        await self.run_kg([_round("c1", "c2", "c3", "c4"), FORCED], mode="keep_going", ceiling=3, gate=False)
        self.assertEqual(len(self.gate_calls), 1)
        self.assertEqual(self.gate_calls[0]["extensions_used"], 0)
        self.assertIn("Best effort.", self.text())

    async def test_past_the_ceiling_with_nothing_left_to_ask_it_ends_with_a_forced_answer(self):
        await self.run_kg([_round("c1", "c2", "c3", "c4"), FORCED], mode="keep_going", ceiling=3, max_extensions=0)
        self.assertEqual(self.gate_calls, [])
        self.assertIn("Best effort.", self.text())

    async def test_the_answer_at_the_ceiling_can_be_yes_and_the_task_goes_on(self):
        await self.run_kg([_round("c1", "c2", "c3", "c4"), FINAL], mode="keep_going", ceiling=3, gate=True)
        self.assertEqual(len(self.gate_calls), 1)
        self.assertEqual(self.dispatcher.execute_tool.await_count, 4)

    async def test_the_ceiling_question_says_so_and_gives_the_numbers(self):
        await self.run_kg([_round("c1", "c2", "c3", "c4"), FORCED], mode="keep_going", ceiling=3, gate=False)
        kw = self.gate_calls[0]
        self.assertIs(kw["at_ceiling"], True)
        self.assertEqual((kw["tool_calls_total"], kw["tool_call_ceiling"]), (3, 3))

    async def test_an_ordinary_question_says_it_is_not_the_ceiling(self):
        await self.run_kg([_round_of_two(), FORCED], mode="ask", gate=False)
        kw = self.gate_calls[0]
        self.assertIs(kw["at_ceiling"], False)
        self.assertEqual(kw["tool_call_ceiling"], 300)

    async def test_a_plain_yes_at_the_ceiling_asks_again_at_the_next_limit(self):
        # ceiling 3, limit 1: asked at c4 (at the ceiling); a plain yes gives one more limit, and c5 is at the ceiling again
        await self.run_kg([_round("c1", "c2", "c3", "c4", "c5"), FORCED], mode="keep_going", ceiling=3, gate_keeps_going=False)
        self.assertEqual([kw["at_ceiling"] for kw in self.gate_calls], [True, True])

    async def test_keep_going_at_the_ceiling_buys_another_ceiling(self):
        # asked once at c4 and answered "keep going": the ceiling is now 6, so c5 and c6 pass without asking and c7 asks again
        await self.run_kg([_round("c1", "c2", "c3", "c4", "c5", "c6", "c7"), FORCED], mode="keep_going", ceiling=3, gate_keeps_going=True)
        self.assertEqual([(kw["tool_calls_total"], kw["tool_call_ceiling"]) for kw in self.gate_calls], [(3, 3), (6, 6)])

    async def test_a_renewed_ceiling_lets_the_calls_through_and_is_what_the_question_reports(self):
        await self.run_kg([_round("c1", "c2", "c3", "c4", "c5", "c6", "c7"), FORCED], mode="keep_going", ceiling=3, gate=False, renewals=1)
        # c4..c6 passed without a question (the ceiling is 3 x 2); the question comes at c7 (a terminal cap drops its round whole)
        self.assertEqual([(kw["tool_calls_total"], kw["tool_call_ceiling"]) for kw in self.gate_calls], [(6, 6)])

    async def test_the_ceiling_counts_the_whole_task_not_one_limit(self):
        await self.run_kg([_round("c1", "c2", "c3"), FINAL], mode="keep_going", ceiling=100)
        self.assertEqual(self.agent._tool_calls_total, 3)

    def test_the_default_ceiling_and_its_override(self):
        import subprocess
        import sys
        code = "import config.settings as s; print(s.STEP_LIMIT_HARD_CEILING)"
        run = lambda env: subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=120).stdout.split()[-1]
        import os
        base = {k: v for k, v in os.environ.items() if k != "EVA_STEP_HARD_CEILING"}
        self.assertEqual(run(base), "300")
        self.assertEqual(run({**base, "EVA_STEP_HARD_CEILING": "500"}), "500")


if __name__ == "__main__":
    unittest.main()
