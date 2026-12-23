"""
The model asks the user a question in the middle of a run (UX-03, 2026-12-06): the ask_user tool and core/execution/question_gate.py.

A blocking tool call with 1 to 4
multiple-choice questions, a free "Other" and a skip, whose answer is the tool's result. Tested as the other pauses are
(tests/test_gate_events_unit.py): a real wait through the broker, the answer through the real resolve and API functions, and what
reaches the stream, the app-wide feed, the running list and the record.
"""
from __future__ import annotations

import asyncio
import json
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.broker import local_broker
from core.execution import question_gate as qg
from core.execution.models import ConversationExecution, ExecutionStatus
from core.execution.redis_registry import redis_execution_registry as registry
from core.record import context as record_context
from core.record import view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter


def Q(text="Which database?", header="Database", labels=("PostgreSQL", "SQLite"), multi=False):
    return {"question": text, "header": header, "options": [{"label": l, "description": f"use {l}"} for l in labels], "multi_select": multi}


# ---------------------------------------------------------------------------------------------------------------------
# 1. what is asked, and what is answered
# ---------------------------------------------------------------------------------------------------------------------

class TestQuestionsAreChecked(unittest.TestCase):

    def test_a_good_question_is_kept_whole(self):
        out = qg.normalise_questions([Q(multi=True)])
        self.assertEqual(out[0]["header"], "Database")
        self.assertEqual([o["label"] for o in out[0]["options"]], ["PostgreSQL", "SQLite"])
        self.assertTrue(out[0]["multi_select"])

    def test_text_is_trimmed_and_a_missing_description_is_empty(self):
        out = qg.normalise_questions([{"question": "  Pick one?  ", "header": " Pick ", "options": [{"label": " A "}, {"label": "B"}]}])
        self.assertEqual((out[0]["question"], out[0]["header"], out[0]["options"][0]), ("Pick one?", "Pick", {"label": "A", "description": ""}))
        self.assertFalse(out[0]["multi_select"])

    def test_how_many_questions(self):
        for bad in (None, [], "x", [Q(f"q{i}") for i in range(5)]):
            with self.assertRaises(qg.QuestionError):
                qg.normalise_questions(bad)
        self.assertEqual(len(qg.normalise_questions([Q(f"q{i}") for i in range(4)])), 4)

    def test_each_refusal_says_what_to_change(self):
        cases = [
            (Q(text=""), "'question' is required"),
            (Q(text="x" * 501), "at most 500"),
            (Q(header=""), "'header'"),
            (Q(header="thirteen char"), "at most 12"),
            (Q(labels=("only",)), "2 to 4 options"),
            (Q(labels=("a", "b", "c", "d", "e")), "2 to 4 options"),
            (Q(labels=("same", "same")), "two options are called 'same'"),
            (Q(labels=("a", "")), "'label' is required"),
            (Q(labels=("x" * 61, "b")), "at most 60"),
            ({**Q(), "options": [{"label": "a", "description": "d" * 301}, {"label": "b"}]}, "at most 300"),
            ({**Q(), "options": "nope"}, "2 to 4 options"),
            ("not an object", "must be an object"),
        ]
        for item, text in cases:
            with self.subTest(text=text), self.assertRaises(qg.QuestionError) as err:
                qg.normalise_questions([item])
            self.assertIn(text, str(err.exception))

    def test_the_same_question_twice_is_refused(self):
        with self.assertRaises(qg.QuestionError) as err:
            qg.normalise_questions([Q("Same?"), Q("Same?", header="Other")])
        self.assertIn("repeats", str(err.exception))


class TestAnswersAreChecked(unittest.TestCase):
    single = [Q("Which database?")]
    two = [Q("Which database?"), Q("Which tools?", "Tools", ("lint", "test", "docs"), multi=True)]

    def test_a_single_answer_is_an_option_or_typed_text(self):
        self.assertEqual(qg.check_answer(self.single, {"Which database?": "SQLite"}, None, False)["answers"], {"Which database?": "SQLite"})
        self.assertEqual(qg.check_answer(self.single, {"Which database?": " MySQL, I already run it "}, None, False)["answers"],
                         {"Which database?": "MySQL, I already run it"})                                  # "Other"

    def test_a_multi_select_answer_is_a_list(self):
        got = qg.check_answer(self.two, {"Which database?": "SQLite", "Which tools?": ["lint", "my own tool"]}, None, False)
        self.assertEqual(got["answers"]["Which tools?"], ["lint", "my own tool"])
        self.assertEqual(qg.check_answer(self.two, {"Which database?": "SQLite", "Which tools?": "docs"}, None, False)["answers"]["Which tools?"], ["docs"])

    def test_every_question_needs_an_answer(self):
        with self.assertRaises(qg.QuestionError) as err:
            qg.check_answer(self.two, {"Which database?": "SQLite"}, None, False)
        self.assertIn("'Which tools?' has no answer", str(err.exception))

    def test_a_key_that_is_not_a_question_is_refused(self):
        with self.assertRaises(qg.QuestionError) as err:
            qg.check_answer(self.single, {"Which database?": "SQLite", "Another?": "x"}, None, False)
        self.assertIn("not one of the questions", str(err.exception))

    def test_wrong_shapes_are_refused(self):
        for answers in ({"Which database?": ["a", "b"]}, {"Which database?": ""}, {"Which database?": None}, {"Which database?": "x" * 2001}):
            with self.subTest(answers=answers), self.assertRaises(qg.QuestionError):
                qg.check_answer(self.single, answers, None, False)
        with self.assertRaises(qg.QuestionError):
            qg.check_answer(self.two, {"Which database?": "a", "Which tools?": []}, None, False)
        with self.assertRaises(qg.QuestionError):
            qg.check_answer(self.single, ["not", "a", "map"], None, False)

    def test_a_free_reply_stands_in_for_the_answers(self):
        got = qg.check_answer(self.two, None, "  Use whatever the team already uses  ", False)
        self.assertEqual((got["answers"], got["response"], got["dismiss"]), ({}, "Use whatever the team already uses", False))
        with self.assertRaises(qg.QuestionError):
            qg.check_answer(self.single, None, "x" * 2001, False)

    def test_nothing_at_all_is_not_an_answer(self):
        with self.assertRaises(qg.QuestionError):
            qg.check_answer(self.single, None, None, False)
        with self.assertRaises(qg.QuestionError):
            qg.check_answer(self.single, {}, "   ", False)

    def test_one_question_of_a_set_can_be_skipped(self):
        got = qg.check_answer(self.two, {"Which database?": "SQLite"}, None, False, ["Which tools?"])
        self.assertEqual(got, {"dismiss": False, "answers": {"Which database?": "SQLite"}, "response": None, "skipped": ["Which tools?"]})

    def test_skipped_comes_back_in_the_order_asked(self):
        three = self.two + [qg.normalise_questions([Q("Which editor?", "Editor", ("vim", "code"))])[0]]
        got = qg.check_answer(three, {"Which tools?": ["lint"]}, None, False, ["Which editor?", "Which database?"])
        self.assertEqual(got["skipped"], ["Which database?", "Which editor?"])

    def test_every_question_skipped_is_a_skip_of_the_set(self):
        got = qg.check_answer(self.two, None, None, False, ["Which tools?", "Which database?"])
        self.assertEqual(got, {"dismiss": True, "answers": {}, "response": None, "skipped": []})

    def test_a_question_neither_answered_nor_skipped_is_refused_and_named(self):
        with self.assertRaises(qg.QuestionError) as err:
            qg.check_answer(self.two, {"Which database?": "SQLite"}, None, False, [])
        self.assertIn("'Which tools?' has no answer", str(err.exception))
        self.assertIn("skipped", str(err.exception))

    def test_an_answer_with_every_question_also_skipped_is_refused_not_taken_as_a_skip(self):
        # found live (2026-12-07): this was taken as "skip all" by the run while the API said "answered"
        with self.assertRaises(qg.QuestionError) as err:
            qg.check_answer(self.two, {"Which database?": "SQLite"}, None, False, ["Which database?", "Which tools?"])
        self.assertIn("both answered and skipped", str(err.exception))

    def test_a_free_reply_with_every_question_skipped_keeps_the_reply(self):
        got = qg.check_answer(self.two, None, "Ask me tomorrow", False, ["Which database?", "Which tools?"])
        self.assertEqual((got["dismiss"], got["response"], got["skipped"]), (False, "Ask me tomorrow", ["Which database?", "Which tools?"]))

    def test_a_question_both_answered_and_skipped_is_refused(self):
        with self.assertRaises(qg.QuestionError) as err:
            qg.check_answer(self.two, {"Which database?": "SQLite", "Which tools?": ["lint"]}, None, False, ["Which tools?"])
        self.assertIn("both answered and skipped", str(err.exception))

    def test_skipped_must_be_a_list_of_texts_and_says_so(self):
        for bad in ("Which tools?", [1], [None], {"Which tools?": True}):
            with self.subTest(bad=bad), self.assertRaises(qg.QuestionError) as err:
                qg.check_answer(self.two, {"Which database?": "SQLite"}, None, False, bad)
            self.assertIn("'skipped' is a list of the questions' texts", str(err.exception))

    def test_a_free_reply_keeps_the_skipped_questions_named(self):
        got = qg.check_answer(self.two, None, "Whatever the team uses", False, ["Which tools?"])
        self.assertEqual(got, {"dismiss": False, "answers": {}, "response": "Whatever the team uses", "skipped": ["Which tools?"]})

    def test_a_skipped_text_that_was_not_asked_is_refused(self):
        with self.assertRaises(qg.QuestionError) as err:
            qg.check_answer(self.two, {"Which database?": "SQLite"}, None, False, ["Which tools?", "Something else?"])
        self.assertIn("'Something else?' in 'skipped'", str(err.exception))
        for bad in ("Which tools?", [1], [None]):
            with self.subTest(bad=bad), self.assertRaises(qg.QuestionError):
                qg.check_answer(self.two, {"Which database?": "SQLite"}, None, False, bad)

    def test_a_skip_needs_nothing_else(self):
        self.assertEqual(qg.check_answer(self.two, None, None, True), {"dismiss": True, "answers": {}, "response": None, "skipped": []})
        self.assertTrue(qg.check_answer(self.two, {"junk": 1}, "x", True)["dismiss"])


# ---------------------------------------------------------------------------------------------------------------------
# 2. the wait itself, through the real broker
# ---------------------------------------------------------------------------------------------------------------------

class Wait(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user, self.conv = f"uq-{uuid.uuid4().hex[:8]}", f"conv-{uuid.uuid4().hex[:8]}"
        self.events = []

        async def publish(user_id, payload):
            if user_id == self.user:
                self.events.append(payload)

        for p in (patch.object(local_broker, "publish_event", new=publish), patch("config.settings.APPROVAL_CANCEL_POLL_SECONDS", 0.05)):
            p.start()
            self.addCleanup(p.stop)
        self.writer = RecordWriter.for_conversation(self.user, self.conv)
        await self.writer.user_message("go")
        token = record_context.set_current(self.writer)
        self.addCleanup(record_context.reset, token)

    def execution(self, mode="conversational"):
        ex = ConversationExecution(execution_id=str(uuid.uuid4()), conversation_id=self.conv, user_id=self.user, session_id="s",
                                   status=ExecutionStatus.RUNNING, buffer=None)
        ex.execution_mode = mode
        return ex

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

    def ask(self, execution, questions=None, **kw):
        questions = qg.normalise_questions(questions or [Q()])
        return asyncio.create_task(qg.gate_question(execution, questions, call_id="call-1", **kw))

    def rows(self):
        ref = StreamRef.conversation(self.user, self.conv)
        return [r for r in view.all_messages(ref, with_notices=True) if r.type == "question"]

    def chunks(self, execution):
        return [c for c in local_broker.get_shadow_buffer(execution.execution_id).chunks_from(0) if str(c.get("type", "")).startswith("question")]


class TestTheWait(Wait):

    async def test_it_asks_and_the_answer_comes_back(self):
        ex = self.execution()
        before = time.time()
        task = self.ask(ex, [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)])
        asked = await self.until("execution.awaiting_input", task)
        # the app-wide feed
        self.assertEqual((asked["execution_id"], asked["conversation_id"], asked["execution_mode"]), (ex.execution_id, self.conv, "conversational"))
        self.assertEqual([q["header"] for q in asked["questions"]], ["Database", "Tools"])
        self.assertGreaterEqual(asked["expires_at"], before + 3500)
        self.assertTrue(asked["summary"])
        # the run is waiting, here and in the broker
        self.assertEqual(ex.status, ExecutionStatus.AWAITING_INPUT)
        # the chat's stream
        [required] = self.chunks(ex)
        self.assertEqual((required["type"], required["question_token"], required["call_id"]), ("question_required", asked["question_token"], "call-1"))
        self.assertEqual(required["questions"], asked["questions"])
        self.assertEqual(self.named("execution.input_resolved"), [])
        # answer
        self.assertTrue(await qg.resolve_question(ex.execution_id, asked["question_token"],
                                                  answers={"Which database?": "SQLite", "Which tools?": ["lint", "my own"]}))
        got = await asyncio.wait_for(task, 5)
        self.assertEqual(got, {"outcome": "answered", "answers": {"Which database?": "SQLite", "Which tools?": ["lint", "my own"]}, "response": None, "skipped": []})
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)
        self.assertFalse(ex.cancel_token.cancelled)
        done = await self.until("execution.input_resolved")
        self.assertEqual((done["question_token"], done["outcome"], done["conversation_id"]), (asked["question_token"], "answered", self.conv))
        self.assertEqual([c["type"] for c in self.chunks(ex)], ["question_required", "question_resolved"])
        self.assertEqual(self.chunks(ex)[1]["outcome"], "answered")
        [row] = self.rows()
        self.assertEqual(row.content, "Asked: Database → SQLite; Tools → lint, my own")
        self.assertEqual((row.detail["outcome"], row.detail["gate"], row.detail["call_id"], row.tool_call_id), ("answered", "question", "call-1", "call-1"))
        self.assertEqual(row.detail["answers"]["Which tools?"], ["lint", "my own"])

    async def test_the_restart_marker_and_the_pending_state_exist_only_while_it_waits(self):
        from core.execution.gate_markers import _marker_path
        from core.execution.redis_registry import redis_execution_registry
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        marker = _marker_path(ex.execution_id)
        self.assertTrue(marker.exists())                                                  # a restart finds the run that was waiting
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")).get("gate_kind"), "question")
        client = await redis_execution_registry.connect()
        held = await client.hgetall(f"execution:{ex.execution_id}")
        self.assertEqual(held.get("pending_question_token"), asked["question_token"])
        self.assertEqual(held.get("pending_question_call_id"), "call-1")
        await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True)
        await asyncio.wait_for(task, 5)
        self.assertFalse(marker.exists())
        held = await client.hgetall(f"execution:{ex.execution_id}") or {}
        self.assertFalse([k for k in held if k.startswith("pending_question")])

    async def test_the_marker_goes_after_a_timeout_and_after_a_stop_too(self):
        from core.execution.gate_markers import _marker_path
        ex = self.execution()
        await asyncio.wait_for(self.ask(ex, timeout_seconds=1), 10)
        self.assertFalse(_marker_path(ex.execution_id).exists())
        ex2 = self.execution()
        task = self.ask(ex2)
        await self.until("execution.awaiting_input", task)
        await registry.mark_execution_cancelled(ex2.execution_id, reason="user")
        await asyncio.wait_for(task, 5)
        self.assertFalse(_marker_path(ex2.execution_id).exists())

    async def test_an_answer_after_the_run_was_stopped_is_not_taken_and_does_not_revive_it(self):
        # found live: an answer 26 ms after a Stop was accepted, and the run was then put back to running from cancelled
        from core.execution.redis_registry import redis_execution_registry
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        await redis_execution_registry.mark_execution_cancelled(ex.execution_id, reason="user")
        ex.status = ExecutionStatus.CANCELLED                              # what POST /cancel does to the run in memory
        self.assertFalse(await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True))
        got = await asyncio.wait_for(task, 5)                               # the wait notices the Stop on its own
        self.assertEqual(got["outcome"], "cancelled")
        self.assertTrue(ex.cancel_token.cancelled)

    async def test_a_run_stopped_meanwhile_stays_stopped_when_an_answer_races_the_stop(self):
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        self.assertTrue(await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True))
        ex.status = ExecutionStatus.CANCELLED                              # the Stop landed between the answer and the wake-up
        await asyncio.wait_for(task, 5)
        self.assertEqual(ex.status, ExecutionStatus.CANCELLED)

    async def test_a_stop_that_cancels_the_tools_own_task_still_cleans_up_and_tells_everyone(self):
        # found live: Stop cancels the running tool's task, and the wait runs inside it: the marker, the pending state, the record
        # and the feed event were all left undone
        from core.execution.gate_markers import _marker_path
        from core.execution.redis_registry import redis_execution_registry
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task                                                      # the cancel is not swallowed
        self.assertFalse(_marker_path(ex.execution_id).exists())
        client = await redis_execution_registry.connect()
        held = await client.hgetall(f"execution:{ex.execution_id}") or {}
        self.assertFalse([k for k in held if k.startswith("pending_question")])
        self.assertFalse(await client.exists(qg._pending_key(asked["question_token"])))
        done = await self.until("execution.input_resolved")
        self.assertEqual((done["outcome"], done["question_token"]), ("cancelled", asked["question_token"]))
        self.assertEqual([c["type"] for c in self.chunks(ex)], ["question_required", "question_resolved"])
        self.assertTrue(ex.cancel_token.cancelled)
        self.assertEqual(self.rows()[0].content, "Stopped while asking a question")

    async def test_a_stop_while_the_question_is_still_being_announced_also_cleans_up(self):
        # found by the full suite (2026-12-07): the feed event is out (the card is on screen) but the record write has not finished;
        # a Stop at that moment skipped the cleanup, leaving the gate marker and the pending state
        from core.execution.gate_markers import _marker_path
        from core.execution.redis_registry import redis_execution_registry
        from core.record import context as rc
        ex = self.execution()
        writing, never = asyncio.Event(), asyncio.Event()
        real = rc.record_event

        async def slow_record(execution, kind, canon):
            if canon.get("event") == "requested":
                writing.set()
                await never.wait()                                             # the write is still going when the Stop lands
            return await real(execution, kind, canon)
        with patch.object(rc, "record_event", new=slow_record):
            task = self.ask(ex)
            await asyncio.wait_for(writing.wait(), 5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(_marker_path(ex.execution_id).exists())
        client = await redis_execution_registry.connect()
        held = await client.hgetall(f"execution:{ex.execution_id}") or {}
        self.assertFalse([k for k in held if k.startswith("pending_question")])
        self.assertEqual((await self.until("execution.input_resolved"))["outcome"], "cancelled")
        self.assertTrue(ex.cancel_token.cancelled)

    async def test_a_second_answer_straight_after_the_first_is_not_taken(self):
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        first = await qg.resolve_question(ex.execution_id, asked["question_token"], answers={"Which database?": "SQLite"})
        second = await qg.resolve_question(ex.execution_id, asked["question_token"], answers={"Which database?": "PostgreSQL"})
        self.assertEqual((first, second), (True, False))                 # before the wait has even woken up
        self.assertEqual((await asyncio.wait_for(task, 5))["answers"], {"Which database?": "SQLite"})

    async def test_an_answer_that_cannot_be_read_counts_as_no_answer_and_the_run_goes_on(self):
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        from core.execution.redis_registry import redis_execution_registry
        client = await redis_execution_registry.connect()
        await client.rpush(qg._answer_key(asked["question_token"]), "{not json")
        got = await asyncio.wait_for(task, 5)
        self.assertEqual((got["outcome"], got["answers"]), ("timed_out", {}))
        self.assertFalse(ex.cancel_token.cancelled)
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)

    async def test_a_free_reply(self):
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        self.assertTrue(await qg.resolve_question(ex.execution_id, asked["question_token"], response="Neither: use files"))
        got = await asyncio.wait_for(task, 5)
        self.assertEqual((got["outcome"], got["answers"], got["response"]), ("answered", {}, "Neither: use files"))
        self.assertEqual(self.rows()[0].content, "Asked: Neither: use files")

    async def test_a_skip_is_not_an_error_and_does_not_stop_the_run(self):
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        self.assertTrue(await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True))
        self.assertEqual((await asyncio.wait_for(task, 5))["outcome"], "dismissed")
        self.assertEqual((await self.until("execution.input_resolved"))["outcome"], "dismissed")
        self.assertFalse(ex.cancel_token.cancelled)
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)
        self.assertEqual(self.rows()[0].content, "Asked: Database (skipped)")

    async def test_no_answer_in_time_does_not_end_the_run(self):
        # unlike a plan or tool approval that times out: the model is told, and decides
        ex = self.execution()
        got = await asyncio.wait_for(self.ask(ex, timeout_seconds=1), 10)
        self.assertEqual(got["outcome"], "timed_out")
        self.assertEqual((await self.until("execution.input_resolved"))["outcome"], "timed_out")
        self.assertFalse(ex.cancel_token.cancelled)
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)
        self.assertEqual(self.rows()[0].content, "Asked: Database (no answer in time)")

    async def test_stop_ends_the_wait_at_once(self):
        ex = self.execution()
        task = self.ask(ex)
        await self.until("execution.awaiting_input", task)
        started = time.monotonic()
        await registry.mark_execution_cancelled(ex.execution_id, reason="user")
        got = await asyncio.wait_for(task, 5)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(got["outcome"], "cancelled")
        self.assertEqual((await self.until("execution.input_resolved"))["outcome"], "cancelled")
        self.assertTrue(ex.cancel_token.cancelled)
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)                  # from where a cancel is a legal move
        self.assertEqual(self.rows()[0].content, "Stopped while asking a question")

    async def test_an_answer_that_does_not_fit_is_refused_and_the_question_stays_open(self):
        ex = self.execution()
        task = self.ask(ex, [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)])
        asked = await self.until("execution.awaiting_input", task)
        with self.assertRaises(qg.QuestionError) as err:
            await qg.resolve_question(ex.execution_id, asked["question_token"], answers={"Which database?": "SQLite"})
        self.assertIn("'Which tools?' has no answer", str(err.exception))
        self.assertFalse(task.done())
        self.assertEqual(self.named("execution.input_resolved"), [])
        self.assertTrue(await qg.resolve_question(ex.execution_id, asked["question_token"],
                                                  answers={"Which database?": "SQLite", "Which tools?": ["lint"]}))
        self.assertEqual((await asyncio.wait_for(task, 5))["outcome"], "answered")

    async def test_an_unknown_wrong_or_second_answer_is_not_taken(self):
        ex = self.execution()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        token = asked["question_token"]
        self.assertFalse(await qg.resolve_question(ex.execution_id, "not-a-token", dismiss=True))
        self.assertFalse(await qg.resolve_question("another-run", token, dismiss=True))                  # the token of a different run
        self.assertFalse(task.done())
        self.assertTrue(await qg.resolve_question(ex.execution_id, token, dismiss=True))
        await asyncio.wait_for(task, 5)
        self.assertFalse(await qg.resolve_question(ex.execution_id, token, dismiss=True))                # already answered

    async def test_a_late_answer_after_the_time_out_is_not_taken(self):
        ex = self.execution()
        task = self.ask(ex, timeout_seconds=1)
        asked = await self.until("execution.awaiting_input", task)
        await asyncio.wait_for(task, 10)
        self.assertFalse(await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True))

    async def test_a_run_in_a_state_that_cannot_pause_still_waits_and_answers(self):
        ex = self.execution()
        ex.status = ExecutionStatus.VERIFYING                                  # RUNNING is the only state the table lets pause
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        self.assertEqual(ex.status, ExecutionStatus.VERIFYING)                 # not moved
        await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True)
        await asyncio.wait_for(task, 5)
        self.assertEqual(ex.status, ExecutionStatus.VERIFYING)                 # and not forced to running afterwards

    async def test_two_runs_ask_at_once_without_mixing_answers(self):
        a, b = self.execution(), self.execution()
        ta, tb = self.ask(a, [Q("A?", "A")]), self.ask(b, [Q("B?", "B")])
        for _ in range(200):
            if len(self.named("execution.awaiting_input")) == 2:
                break
            await asyncio.sleep(0.02)
        asked = {e["execution_id"]: e for e in self.named("execution.awaiting_input")}
        await qg.resolve_question(b.execution_id, asked[b.execution_id]["question_token"], answers={"B?": "b-answer"})
        await qg.resolve_question(a.execution_id, asked[a.execution_id]["question_token"], answers={"A?": "a-answer"})
        self.assertEqual((await asyncio.wait_for(ta, 5))["answers"], {"A?": "a-answer"})
        self.assertEqual((await asyncio.wait_for(tb, 5))["answers"], {"B?": "b-answer"})

    async def test_a_background_helper_is_named_on_the_feed(self):
        ex = self.execution("subagent_background")
        ex.caller_agent_name = "researcher"
        task = self.ask(ex, timeout_seconds=1)
        asked = await self.until("execution.awaiting_input", task)
        self.assertEqual((asked["execution_mode"], asked.get("daemon_name")), ("subagent_background", "researcher"))
        await asyncio.wait_for(task, 10)


# ---------------------------------------------------------------------------------------------------------------------
# 3. the running list and the answer endpoint
# ---------------------------------------------------------------------------------------------------------------------

class TestRunningListAndEndpoint(Wait):

    async def registered(self):
        from core.execution import execution_registry
        ex = await execution_registry.create_execution_record(conversation_id=self.conv, user_id=self.user, session_id="",
                                                              execution_mode="conversational", execution_id=str(uuid.uuid4()))
        ex.status = ExecutionStatus.RUNNING
        from core.execution.redis_registry import redis_execution_registry
        await redis_execution_registry.mark_execution_running(ex.execution_id)
        return ex

    async def test_a_waiting_run_shows_its_question_in_the_running_list(self):
        from api.executions import _open_question, list_running_executions
        ex = await self.registered()
        self.assertEqual(await _open_question(ex, self.user), {})                       # not waiting yet
        task = self.ask(ex, [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)])
        asked = await self.until("execution.awaiting_input", task)
        fields = await _open_question(ex, self.user)
        self.assertEqual((fields["question_token"], fields["questions"], fields["expires_at"]),
                         (asked["question_token"], asked["questions"], asked["expires_at"]))
        self.assertEqual(await _open_question(ex, "someone-else"), {})                  # only to the run's owner
        [row] = [r for r in await list_running_executions(auth={"user_id": self.user}) if r.execution_id == ex.execution_id]
        self.assertEqual((row.status, row.question_token, len(row.questions)), ("awaiting_input", asked["question_token"], 2))
        self.assertIsNone(row.approval_token)
        await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True)
        await asyncio.wait_for(task, 5)
        self.assertEqual(await _open_question(ex, self.user), {})                       # gone once answered

    async def test_the_brokers_status_follows_the_wait(self):
        from core.execution.redis_registry import redis_execution_registry
        ex = await self.registered()
        client = await redis_execution_registry.connect()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        self.assertEqual((await client.hgetall(f"execution:{ex.execution_id}")).get("status"), "awaiting_input")
        await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True)
        await asyncio.wait_for(task, 5)
        self.assertEqual((await client.hgetall(f"execution:{ex.execution_id}")).get("status"), "running")

    async def test_a_question_that_has_expired_is_not_listed(self):
        from api.executions import _open_question
        ex = await self.registered()
        task = self.ask(ex, timeout_seconds=1)
        await self.until("execution.awaiting_input", task)
        with patch("time.time", return_value=time.time() + 5000):
            self.assertEqual(await _open_question(ex, self.user), {})
        await asyncio.wait_for(task, 10)

    async def test_the_endpoint_answers_skips_and_refuses(self):
        from fastapi import HTTPException
        from api.approval import QuestionAnswerRequest, answer_question
        ex = await self.registered()
        auth = {"user_id": self.user}

        async def call(token, **kw):
            return await answer_question(ex.execution_id, QuestionAnswerRequest(question_token=token, **kw), auth=auth)

        task = self.ask(ex, [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)])
        asked = await self.until("execution.awaiting_input", task)
        token = asked["question_token"]
        with self.assertRaises(HTTPException) as err:                                   # 422 names the question that is missing
            await call(token, answers={"Which database?": "SQLite"})
        self.assertEqual(err.exception.status_code, 422)
        self.assertIn("Which tools?", err.exception.detail)
        with self.assertRaises(HTTPException) as err:
            await call("nope", dismiss=True)
        self.assertEqual(err.exception.status_code, 404)
        out = await call(token, answers={"Which database?": "SQLite", "Which tools?": ["lint"]})
        self.assertEqual(out, {"status": "answered", "execution_id": ex.execution_id, "question_token": token})
        self.assertEqual((await asyncio.wait_for(task, 5))["outcome"], "answered")
        with self.assertRaises(HTTPException) as err:                                   # a second answer
            await call(token, dismiss=True)
        self.assertEqual(err.exception.status_code, 404)

    async def test_a_skip_through_the_endpoint(self):
        from api.approval import QuestionAnswerRequest, answer_question
        ex = await self.registered()
        task = self.ask(ex)
        asked = await self.until("execution.awaiting_input", task)
        out = await answer_question(ex.execution_id, QuestionAnswerRequest(question_token=asked["question_token"], dismiss=True),
                                    auth={"user_id": self.user})
        self.assertEqual(out["status"], "dismissed")
        self.assertEqual((await asyncio.wait_for(task, 5))["outcome"], "dismissed")

    async def test_skipping_one_question_through_the_endpoint_reaches_every_reader(self):
        # 2026-12-07 (frontend request): Skip moves to the next question; the answer carries the skipped ones
        from api.approval import QuestionAnswerRequest, answer_question
        ex = await self.registered()
        task = self.ask(ex, [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)])
        asked = await self.until("execution.awaiting_input", task)
        out = await answer_question(ex.execution_id, QuestionAnswerRequest(question_token=asked["question_token"],
                                    answers={"Which database?": "SQLite"}, skipped=["Which tools?"]), auth={"user_id": self.user})
        self.assertEqual(out["status"], "answered")
        got = await asyncio.wait_for(task, 5)
        self.assertEqual((got["outcome"], got["answers"], got["skipped"]), ("answered", {"Which database?": "SQLite"}, ["Which tools?"]))
        resolved = [c for c in self.chunks(ex) if c["type"] == "question_resolved"][0]
        self.assertEqual(resolved["skipped"], ["Which tools?"])                                     # the chat stream
        self.assertEqual((await self.until("execution.input_resolved"))["skipped"], ["Which tools?"])  # the app-wide feed
        row = self.rows()[0]                                                                         # the history after a reload
        self.assertEqual(row.content, "Asked: Database → SQLite; Tools (skipped)")
        self.assertEqual((row.detail["outcome"], row.detail["skipped"]), ("answered", ["Which tools?"]))

    async def test_every_question_skipped_one_by_one_is_a_skip_of_the_set(self):
        from api.approval import QuestionAnswerRequest, answer_question
        ex = await self.registered()
        task = self.ask(ex, [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)])
        asked = await self.until("execution.awaiting_input", task)
        out = await answer_question(ex.execution_id, QuestionAnswerRequest(question_token=asked["question_token"],
                                    skipped=["Which tools?", "Which database?"]), auth={"user_id": self.user})
        self.assertEqual(out["status"], "dismissed")
        self.assertEqual((await asyncio.wait_for(task, 5))["outcome"], "dismissed")

    async def test_a_bad_skip_list_is_a_422_and_the_question_stays_open(self):
        from fastapi import HTTPException
        from api.approval import QuestionAnswerRequest, answer_question
        ex = await self.registered()
        task = self.ask(ex, [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)], timeout_seconds=30)
        asked = await self.until("execution.awaiting_input", task)
        with self.assertRaises(HTTPException) as err:
            await answer_question(ex.execution_id, QuestionAnswerRequest(question_token=asked["question_token"],
                                  answers={"Which database?": "SQLite"}, skipped=["Not asked?"]), auth={"user_id": self.user})
        self.assertEqual(err.exception.status_code, 422)
        self.assertFalse(task.done())
        await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True)
        await asyncio.wait_for(task, 5)

    async def test_someone_elses_run_is_forbidden(self):
        from fastapi import HTTPException
        from api.approval import QuestionAnswerRequest, answer_question
        ex = await self.registered()
        task = self.ask(ex, timeout_seconds=2)
        asked = await self.until("execution.awaiting_input", task)
        with self.assertRaises(HTTPException) as err:
            await answer_question(ex.execution_id, QuestionAnswerRequest(question_token=asked["question_token"], dismiss=True),
                                  auth={"user_id": "a-different-user"})
        self.assertEqual(err.exception.status_code, 403)
        self.assertFalse(task.done())
        await asyncio.wait_for(task, 10)


# ---------------------------------------------------------------------------------------------------------------------
# 4. the tool: what the model sees, and who gets it
# ---------------------------------------------------------------------------------------------------------------------

class TestTheTool(Wait):

    def tool(self, ex):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        t = DefaultToolRegistry.all()["ask_user"]()
        t.execution, t.call_id = ex, "call-9"
        return t

    async def test_the_model_gets_the_answers(self):
        ex = self.execution()
        task = asyncio.create_task(self.tool(ex).run({"questions": [Q()]}))
        asked = await self.until("execution.awaiting_input", task)
        self.assertEqual(self.chunks(ex)[0]["call_id"], "call-9")
        await qg.resolve_question(ex.execution_id, asked["question_token"], answers={"Which database?": "SQLite"})
        out = (await asyncio.wait_for(task, 5)).result
        self.assertEqual(out, {"outcome": "answered", "answers": {"Which database?": "SQLite"}})

    async def test_a_skip_tells_the_model_what_to_do(self):
        ex = self.execution()
        task = asyncio.create_task(self.tool(ex).run({"questions": [Q()]}))
        asked = await self.until("execution.awaiting_input", task)
        await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True)
        out = (await asyncio.wait_for(task, 5)).result
        self.assertEqual(out["outcome"], "dismissed")
        self.assertIn("chose not to answer", out["note"])
        self.assertIn("Decide yourself", out["note"])

    async def test_a_skipped_question_is_named_to_the_model_with_what_to_do(self):
        ex = self.execution()
        task = asyncio.create_task(self.tool(ex).run({"questions": [Q(), Q("Which tools?", "Tools", ("lint", "test"), multi=True)]}))
        asked = await self.until("execution.awaiting_input", task)
        await qg.resolve_question(ex.execution_id, asked["question_token"], answers={"Which database?": "SQLite"}, skipped=["Which tools?"])
        out = (await asyncio.wait_for(task, 5)).result
        self.assertEqual((out["outcome"], out["answers"], out["skipped"]), ("answered", {"Which database?": "SQLite"}, ["Which tools?"]))
        self.assertIn("chose not to answer", out["skipped_note"])
        self.assertIn("Decide those yourself", out["skipped_note"])
        self.assertIn("Do not ask them again", out["skipped_note"])

    async def test_nothing_about_skips_when_nothing_was_skipped(self):
        ex = self.execution()
        task = asyncio.create_task(self.tool(ex).run({"questions": [Q()]}))
        asked = await self.until("execution.awaiting_input", task)
        await qg.resolve_question(ex.execution_id, asked["question_token"], answers={"Which database?": "SQLite"})
        out = (await asyncio.wait_for(task, 5)).result
        self.assertNotIn("skipped", out)
        self.assertNotIn("skipped_note", out)

    # --- a question is asked once per run (2026-12-07, found by the frontend's live test: a plan re-asked a skipped question in a loop)

    TWO = [Q(), Q("Which test runner?", "Tests", ("pytest", "unittest"))]

    async def ask_and_answer(self, ex, questions, **answer):
        before = len(self.named("execution.awaiting_input"))
        task = asyncio.create_task(self.tool(ex).run({"questions": questions}))
        for _ in range(250):                                    # wait for THIS question's event, not an earlier one
            if len(self.named("execution.awaiting_input")) > before:
                break
            await asyncio.sleep(0.02)
        asked = self.named("execution.awaiting_input")[-1]
        await qg.resolve_question(ex.execution_id, asked["question_token"], **answer)
        return (await asyncio.wait_for(task, 5)).result, asked

    async def ask_without_waiting(self, ex, questions):
        before = len(self.named("execution.awaiting_input"))
        out = (await asyncio.wait_for(self.tool(ex).run({"questions": questions}), 5)).result
        self.assertEqual(len(self.named("execution.awaiting_input")), before)              # nobody was asked
        return out

    async def test_a_skipped_question_is_not_asked_again_in_the_same_run(self):
        ex = self.execution()
        await self.ask_and_answer(ex, self.TWO, answers={"Which database?": "SQLite"}, skipped=["Which test runner?"])
        out = await self.ask_without_waiting(ex, [Q("Which test runner?", "Tests", ("pytest", "unittest"))])
        self.assertEqual(out["outcome"], "dismissed")
        self.assertEqual(out["skipped"], ["Which test runner?"])
        self.assertEqual(out["already_asked"], ["Which test runner?"])
        self.assertIn("Do not ask any of them again", out["already_asked_note"])

    async def test_asking_both_again_gives_back_the_answer_and_the_skip_without_asking(self):
        ex = self.execution()
        await self.ask_and_answer(ex, self.TWO, answers={"Which database?": "SQLite"}, skipped=["Which test runner?"])
        out = await self.ask_without_waiting(ex, self.TWO)
        self.assertEqual((out["outcome"], out["answers"], out["skipped"]), ("answered", {"Which database?": "SQLite"}, ["Which test runner?"]))
        self.assertEqual(sorted(out["already_asked"]), ["Which database?", "Which test runner?"])

    async def test_a_reworded_copy_is_recognised(self):
        ex = self.execution()
        await self.ask_and_answer(ex, self.TWO, answers={"Which database?": "SQLite"}, skipped=["Which test runner?"])
        # same words with other case and punctuation; and other words with the same header and options
        out = await self.ask_without_waiting(ex, [Q("which TEST runner", "Tests", ("pytest", "unittest"))])
        self.assertEqual(out["already_asked"], ["which TEST runner"])
        out = await self.ask_without_waiting(ex, [Q("Please pick the runner for the tests", "Tests", ("unittest", "pytest"))])
        self.assertEqual(out["outcome"], "dismissed")

    async def test_the_same_words_with_another_case_and_punctuation_are_the_same_question(self):
        ex = self.execution()
        await self.ask_and_answer(ex, self.TWO, answers={"Which database?": "SQLite"}, skipped=["Which test runner?"])
        # another header and other options: only the words (case, spacing and punctuation aside) can match it
        out = await self.ask_without_waiting(ex, [Q("  which   TEST runner!! ", "Runner", ("nose", "ward"))])
        self.assertEqual(out["already_asked"], ["which   TEST runner!!"])                       # the question as checked (trimmed)

    async def test_only_the_new_questions_are_put_to_the_user(self):
        ex = self.execution()
        await self.ask_and_answer(ex, self.TWO, answers={"Which database?": "SQLite"}, skipped=["Which test runner?"])
        editor = Q("Which editor?", "Editor", ("vim", "code"))
        out, asked = await self.ask_and_answer(ex, [Q(), editor], answers={"Which editor?": "vim"})
        self.assertEqual([q["question"] for q in asked["questions"]], ["Which editor?"])     # the database question was not asked again
        self.assertEqual(out["answers"], {"Which editor?": "vim", "Which database?": "SQLite"})
        self.assertEqual(out["already_asked"], ["Which database?"])

    async def test_after_skip_all_the_set_is_not_asked_again(self):
        ex = self.execution()
        task = asyncio.create_task(self.tool(ex).run({"questions": self.TWO}))
        asked = await self.until("execution.awaiting_input", task)
        await qg.resolve_question(ex.execution_id, asked["question_token"], dismiss=True)
        await asyncio.wait_for(task, 5)
        out = await self.ask_without_waiting(ex, self.TWO)
        self.assertEqual((out["outcome"], sorted(out["skipped"])), ("dismissed", ["Which database?", "Which test runner?"]))

    async def test_a_question_that_timed_out_may_be_asked_again(self):
        ex = self.execution()
        with patch("config.settings.QUESTION_TIMEOUT_SECONDS", 1):
            first = (await asyncio.wait_for(self.tool(ex).run({"questions": [Q()]}), 10)).result
        self.assertEqual(first["outcome"], "timed_out")
        out, asked = await self.ask_and_answer(ex, [Q()], answers={"Which database?": "SQLite"})
        self.assertEqual(out["answers"], {"Which database?": "SQLite"})
        self.assertNotIn("already_asked", out)

    async def test_another_run_asks_again(self):
        await self.ask_and_answer(self.execution(), [Q()], dismiss=True)
        out, _ = await self.ask_and_answer(self.execution(), [Q()], answers={"Which database?": "PostgreSQL"})
        self.assertEqual(out["answers"], {"Which database?": "PostgreSQL"})

    async def test_a_time_out_tells_the_model_the_user_may_be_away(self):
        ex = self.execution()
        with patch("config.settings.QUESTION_TIMEOUT_SECONDS", 1):
            out = (await asyncio.wait_for(self.tool(ex).run({"questions": [Q()]}), 10)).result
        self.assertEqual(out["outcome"], "timed_out")
        self.assertIn("may be away", out["note"])
        self.assertIn("best judgment", out["note"])

    async def test_a_free_reply_is_marked_as_the_users_words(self):
        ex = self.execution()
        task = asyncio.create_task(self.tool(ex).run({"questions": [Q()]}))
        asked = await self.until("execution.awaiting_input", task)
        await qg.resolve_question(ex.execution_id, asked["question_token"], response="Use files")
        out = (await asyncio.wait_for(task, 5)).result
        self.assertEqual((out["outcome"], out["response"]), ("answered", "Use files"))
        self.assertIn("in their own words", out["note"])

    async def test_bad_questions_come_back_as_an_error_without_asking_anyone(self):
        ex = self.execution()
        out = (await self.tool(ex).run({"questions": [Q(labels=("only",))]})).result
        self.assertIn("2 to 4 options", out["error"])
        out = (await self.tool(ex).run({"questions": []})).result
        self.assertIn("1 to 4 questions", out["error"])
        self.assertEqual(self.named("execution.awaiting_input"), [])

    async def test_without_a_run_there_is_nobody_to_ask(self):
        t = self.tool(self.execution())
        t.execution = None
        self.assertIn("nobody to ask", (await t.run({"questions": [Q()]})).result["error"])

    def test_the_tools_wall_clock_limit_outlasts_the_question(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        import config.settings as s
        load_all_tools()
        cls = DefaultToolRegistry.all()["ask_user"]
        self.assertGreater(cls.execution_timeout_seconds, s.QUESTION_TIMEOUT_SECONDS)        # else a long wait is cut off and asked again
        self.assertTrue(cls.interactive_only)

    def test_only_a_run_with_a_user_gets_the_tool(self):
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        for mode, expected in (("conversational", True), ("plan_execute", True), ("", False), ("daemon", False), ("subagent_background", False)):
            with self.subTest(mode=mode):
                self.assertEqual("ask_user" in UserToolRegistry(default_tools=True, execution_mode=mode).tools, expected)
        # how a daemon and a delegated helper build their registry: no mode, the tool list of their config
        for allowed in (None, {"ask_user", "task_list"}):
            reg = UserToolRegistry(default_tools=True, enabled_tools=["ask_user"], allowed_default_tools=allowed)
            self.assertNotIn("ask_user", reg.tools)
        self.assertNotIn("ask_user", UserToolRegistry(default_tools=True, execution_mode="conversational").add_category("filesystem"))
        plain = UserToolRegistry(default_tools=True, execution_mode="")
        self.assertNotIn("ask_user", plain.add_category("general"))

    def test_progressive_chat_lists_it_with_the_other_general_tools(self):
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=True,
                               allowed_categories={"search", "memory", "communication", "general", "filesystem", "git", "shell"})
        self.assertIn("ask_user", reg.tools)


class TestThroughTheDispatcher(Wait):
    """The real dispatcher: no approval is asked whatever the mode (the question IS the interaction), and the wait outlives the default limit."""

    async def run_call(self, mode_value):
        import core.execution.worker  # noqa: F401  (binds the real AgentEngine first)
        from config.settings import set_user_session
        from core.execution import execution_registry
        from core.execution.redis_registry import redis_execution_registry
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        set_user_session(self.user, provider="openai", model="gpt-x", tool_approval_mode=mode_value)
        ex = await execution_registry.create_execution_record(conversation_id=self.conv, user_id=self.user, session_id="",
                                                              execution_mode="conversational", execution_id=str(uuid.uuid4()))
        ex.status = ExecutionStatus.RUNNING
        await redis_execution_registry.mark_execution_running(ex.execution_id)
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational")
        prompts = AsyncMock(return_value=True)
        with patch("core.tools.dispatcher.gate_approval", new=prompts):
            task = asyncio.create_task(ToolDispatcher.execute_tool(
                call_id="call-d", tool_name="ask_user", arguments={"questions": [Q()]}, tool_classes=reg.all_tools(),
                execution_metadata={"execution": ex}))
            asked = await self.until("execution.awaiting_input", task)
            await qg.resolve_question(ex.execution_id, asked["question_token"], answers={"Which database?": "SQLite"})
            result = await asyncio.wait_for(task, 10)
        return result, prompts, asked

    async def test_no_approval_is_asked_in_any_mode_and_the_answer_is_the_result(self):
        for mode_value in ("auto", "always_ask"):
            with self.subTest(mode=mode_value):
                self.events.clear()
                result, prompts, asked = await self.run_call(mode_value)
                prompts.assert_not_awaited()
                self.assertEqual(getattr(result.status, "value", result.status), "success")
                self.assertEqual(self.chunks_for(asked)[0]["call_id"], "call-d")
                self.assertIn("SQLite", json.dumps(result.result if hasattr(result, "result") else result.__dict__, default=str))

    def chunks_for(self, asked):
        return [c for c in local_broker.get_shadow_buffer(asked["execution_id"]).chunks_from(0) if c.get("type") == "question_required"]


# ---------------------------------------------------------------------------------------------------------------------
# 5. a few facts about the build around it
# ---------------------------------------------------------------------------------------------------------------------

class TestAround(unittest.TestCase):

    def test_the_new_status_is_a_pause_the_machine_knows(self):
        from core.execution.transitions import ALLOWED_TRANSITIONS as T
        self.assertIn(ExecutionStatus.AWAITING_INPUT, T[ExecutionStatus.RUNNING])
        self.assertEqual(T[ExecutionStatus.AWAITING_INPUT], {ExecutionStatus.RUNNING, ExecutionStatus.CANCELLED, ExecutionStatus.ABORTED})

    def test_a_chat_with_a_waiting_question_counts_as_busy(self):
        from core.chat.guards import ACTIVE_STATUSES
        self.assertIn("awaiting_input", ACTIVE_STATUSES)

    def test_the_watchdog_and_the_marker_know_it(self):
        import inspect
        from core.execution import worker
        from core.execution.gate_markers import GATE_KIND_QUESTION, _VALID_GATE_KINDS
        self.assertIn(GATE_KIND_QUESTION, _VALID_GATE_KINDS)
        self.assertIn("AWAITING_INPUT", inspect.getsource(worker))


if __name__ == "__main__":
    unittest.main()
