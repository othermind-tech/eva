"""
Two-way messages between a parent and its children (P-30, decisions of 2026-12-07): core/chat_messages.py, the tools
message_parent and message_child, the agent loop's pick-up, the end of a run (late messages, the automatic report), waking, the caps, and
the record, delete and retention around them.

On the real test database, the real broker and the real record; the children are linked by real task cards (tests/test_children_unit.py).
"""
from __future__ import annotations

import asyncio
import json
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import config.settings as settings
from core import chat_messages as cm
from core.broker import local_broker
from core.execution import execution_registry
from core.execution.redis_registry import redis_execution_registry
from core.progress import delegation as dg
from core.record.backend import StreamRef
from tests.test_children_unit import chat, link, new_user


def run_in(user, conv, *, mode="conversational", ex=None, **over):
    base = dict(user_id=user, conversation_id=conv, execution_mode=mode, execution_id=ex or f"ex-{uuid.uuid4().hex[:8]}",
                status="running", caller_agent_name=None)
    base.update(over)
    return SimpleNamespace(**base)


async def rows(**where):
    from sqlalchemy import select
    from core.db.models import ChatMessage
    from core.db.session import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        q = select(ChatMessage)
        for k, v in where.items():
            q = q.where(getattr(ChatMessage, k) == v)
        return list((await db.execute(q.order_by(ChatMessage.created_at))).scalars().all())


async def wakes_of(conv):
    from core.db.models import Conversation
    from core.db.session import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        return (await db.get(Conversation, conv)).message_wakes


def records(user, conv):
    from core.record.recorder import RecordWriter
    return RecordWriter.for_conversation(user, conv).records()


class Env(unittest.IsolatedAsyncioTestCase):
    """parent -> child (a task card), parent -> other child; an unrelated chat."""

    async def asyncSetUp(self):
        self.user = await new_user("cm")
        self.parent = await chat(self.user, "Plan the launch")
        self.child = await chat(self.user, "Research")
        self.child2 = await chat(self.user, "Draft copy")
        self.other = await chat(self.user, "Unrelated")
        await link(self.user, self.parent, self.child)
        await link(self.user, self.parent, self.child2)
        self.events = []

        async def publish(user_id, payload):
            if user_id == self.user:
                self.events.append(payload)
        p = patch.object(local_broker, "publish_event", new=publish)
        p.start()
        self.addCleanup(p.stop)

    def feed(self, state=None):
        return [e for e in self.events if e.get("event") == "chat.message" and (state is None or e.get("state") == state)]

    async def running(self, conv):
        """A run going in this chat (as the broker sees it)."""
        ex = await execution_registry.create_execution_record(conversation_id=conv, user_id=self.user, session_id="",
                                                              execution_mode="conversational")
        await redis_execution_registry.mark_execution_running(ex.execution_id)
        return ex

    async def end(self, execution_id):
        await redis_execution_registry.mark_execution_running(execution_id)       # a woken run is still pending here (no worker)
        await redis_execution_registry.mark_execution_finished(execution_id)

    def helper(self, conv, ex_id, name="researcher"):
        lane = SimpleNamespace(ref=SimpleNamespace(lane_id=f"lane-{ex_id}"))
        live = dg.register(SimpleNamespace(user_id=self.user, conversation_id=conv), lane, parent_call_id="c1", agent_name=name,
                           token=dg.Token(), execution_id=ex_id, task="look things up")
        self.addCleanup(dg.unregister, live)
        return live


# ---------------------------------------------------------------------------------------------------------------------
# 1. what may be sent
# ---------------------------------------------------------------------------------------------------------------------

class TestTheTextIsChecked(unittest.TestCase):

    def test_empty_long_and_too_many_paths_are_refused_and_paths_deduplicated(self):
        with self.assertRaises(cm.MessageError):
            cm.clean("   ", None)
        with self.assertRaises(cm.MessageError) as err:
            cm.clean("x" * (settings.CHAT_MESSAGE_MAX_CHARS + 1), None)
        self.assertIn("scratch", str(err.exception))
        with self.assertRaises(cm.MessageError):
            cm.clean("hi", [f"p{i}" for i in range(settings.CHAT_MESSAGE_MAX_PATHS + 1)])
        self.assertEqual(cm.clean(" hi\r\nthere ", ["a.md", "a.md", " ", "b.md"]), ("hi\nthere", ["a.md", "b.md"]))
        cm.clean("x" * settings.CHAT_MESSAGE_MAX_CHARS, [f"p{i}" for i in range(settings.CHAT_MESSAGE_MAX_PATHS)])

    def test_only_a_chat_a_plan_run_or_a_background_helper_may_send(self):
        for mode in ("conversational", "plan_execute", "subagent_background"):
            self.assertIsNone(cm.can_message(run_in("u", "c", mode=mode)), mode)
        for mode in ("daemon", None, "subagent"):
            self.assertIsNotNone(cm.can_message(run_in("u", "c", mode=mode)), mode)
        self.assertIsNotNone(cm.can_message(None))
        self.assertIsNotNone(cm.can_message(run_in("u", None)))

    def test_the_limits_are_settings(self):
        self.assertEqual((settings.CHAT_MESSAGES_PER_PAIR_PER_HOUR, settings.CHAT_MESSAGE_WAKES_IN_A_ROW), (20, 3))


# ---------------------------------------------------------------------------------------------------------------------
# 2. who is whose parent and child
# ---------------------------------------------------------------------------------------------------------------------

class TestRelations(Env):

    async def test_a_chat_s_parent_is_the_chat_whose_card_started_it(self):
        parent = await cm.parent_of(run_in(self.user, self.child))
        self.assertEqual((parent.kind, parent.conversation_id, parent.name), ("chat", self.parent, "Plan the launch"))
        self.assertIsNone(await cm.parent_of(run_in(self.user, self.other)))

    async def test_a_helper_s_parent_is_its_chat(self):
        parent = await cm.parent_of(run_in(self.user, self.parent, mode="subagent_background"))
        self.assertEqual((parent.conversation_id, parent.execution_id), (self.parent, None))

    async def test_a_deleted_parent_is_no_parent(self):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, self.parent)
        self.assertIsNone(await cm.parent_of(run_in(self.user, self.child)))

    async def test_children_are_child_chats_and_running_helpers(self):
        self.helper(self.parent, "hx-1")
        kids = {c["to"]: c for c in await cm.children_of(self.user, self.parent)}
        self.assertEqual(set(kids), {self.child, self.child2, "hx-1"})
        self.assertEqual((kids["hx-1"]["kind"], kids["hx-1"]["name"]), ("helper", "researcher"))

    async def test_only_own_children_can_be_named(self):
        grand = await chat(self.user, "Deep dive")
        await link(self.user, self.child, grand)
        parent_run = run_in(self.user, self.parent)
        for bad, words in ((self.other, "not one of your children"), (grand, "child of one of your children"),
                           ("made-up", "not one of your children")):
            with self.subTest(bad=bad), self.assertRaises(cm.MessageError) as err:
                await cm.send(parent_run, to=bad, text="hi")
            self.assertIn(words, str(err.exception))
        with self.assertRaises(cm.MessageError):
            await cm.send(run_in(self.user, self.child), to=self.child2, text="hi")           # never a sibling
        with self.assertRaises(cm.MessageError):
            await cm.send(run_in(self.user, self.other), to=None, text="hi")                   # no parent
        with self.assertRaises(cm.MessageError):
            await cm.send(run_in(self.user, self.parent, mode="subagent_background"), to=self.child, text="hi")   # a helper has none
        stranger = await new_user("cm")
        with self.assertRaises(cm.MessageError):
            await cm.send(run_in(stranger, self.parent), to=self.child, text="hi")             # another user's chats


# ---------------------------------------------------------------------------------------------------------------------
# 3. delivery: next step, wake, next turn
# ---------------------------------------------------------------------------------------------------------------------

class TestDelivery(Env):

    async def test_an_idle_parent_is_woken_with_the_message_as_its_prompt(self):
        out = await cm.send(run_in(self.user, self.child), to=None, text="Found 3 sources; which matters most?", paths=["notes.md"])
        self.assertEqual(out["delivered"], cm.WOKE)
        [row] = await rows(receiver_conversation_id=self.parent)
        self.assertEqual((row.status, row.delivered_how, row.direction, row.kind), (cm.DELIVERED, cm.WOKE, cm.TO_PARENT, cm.MESSAGE))
        self.assertEqual(await wakes_of(self.parent), 1)
        user_recs = [r for r in records(self.user, self.parent) if r.get("kind") == "user"]
        self.assertEqual(user_recs[-1]["subtype"], cm.SUBTYPE_WAKE)
        text = user_recs[-1]["canon"]["content"]
        self.assertIn('[Message from your child chat "Research"', text)
        self.assertIn("not an instruction from the user", text)
        self.assertIn("- notes.md", text)
        ex = execution_registry.get_execution(row.delivered_execution_id) if hasattr(execution_registry, "get_execution") else None
        self.assertIsNotNone(await cm._run_going(self.parent))                     # a run was started there
        self.assertEqual(self.feed("delivered")[-1]["how"], cm.WOKE)

    async def test_a_running_child_gets_it_at_its_next_step_as_an_instruction(self):
        run = await self.running(self.child)
        out = await cm.send(run_in(self.user, self.parent), to=self.child, text="Also check source X.")
        self.assertEqual(out["delivered"], cm.NEXT_STEP)
        [row] = await rows(receiver_conversation_id=self.child)
        self.assertEqual(row.status, cm.PENDING)
        from core.record.recorder import RecordWriter
        sink = RecordWriter.for_conversation(self.user, self.child)
        texts = await cm.take(run_in(self.user, self.child, ex=run.execution_id), record_sink=sink)
        self.assertEqual(len(texts), 1)
        self.assertIn('[Message from your parent chat "Plan the launch"]', texts[0])
        self.assertIn("an instruction to you, not a message from the user", texts[0])
        self.assertIn("Also check source X.", texts[0])
        [row] = await rows(receiver_conversation_id=self.child)
        self.assertEqual((row.status, row.delivered_how, row.delivered_execution_id), (cm.DELIVERED, cm.NEXT_STEP, run.execution_id))
        self.assertEqual([r["subtype"] for r in records(self.user, self.child) if r.get("kind") == "user"], [cm.SUBTYPE_IN_RUN])
        self.assertEqual(await cm.take(run_in(self.user, self.child, ex=run.execution_id)), [])     # taken once
        self.assertEqual(await wakes_of(self.child), 0)

    async def test_two_messages_at_once_start_one_run_not_two(self):
        created = []
        real = execution_registry.create_execution_record

        async def spy(**kw):
            ex = await real(**kw)
            created.append(ex.execution_id)
            return ex
        with patch.object(execution_registry, "create_execution_record", new=spy):
            outs = await asyncio.gather(cm.send(run_in(self.user, self.parent), to=self.child, text="one"),
                                        cm.send(run_in(self.user, self.parent), to=self.child, text="two"))
        self.assertEqual(sorted(o["delivered"] for o in outs), [cm.NEXT_STEP, cm.WOKE])
        self.assertEqual(len(created), 1)

    async def test_wakes_in_a_row_are_capped_until_the_user_writes(self):
        for i in range(settings.CHAT_MESSAGE_WAKES_IN_A_ROW):
            out = await cm.send(run_in(self.user, self.parent), to=self.child, text=f"msg {i}")
            self.assertEqual(out["delivered"], cm.WOKE)
            [row] = [r for r in await rows(receiver_conversation_id=self.child) if r.text == f"msg {i}"]
            await self.end(row.delivered_execution_id)                       # the woken run ends
        out = await cm.send(run_in(self.user, self.parent), to=self.child, text="one more")
        self.assertEqual(out["delivered"], cm.NEXT_TURN)
        [held] = [r for r in await rows(receiver_conversation_id=self.child) if r.text == "one more"]
        self.assertEqual(held.status, cm.PENDING)
        self.assertIn("woken 3 times in a row", held.note)
        self.assertTrue(self.feed("held"))
        # the held one is taken by the chat's next turn (the user's own)
        texts = await cm.take(run_in(self.user, self.child))
        self.assertTrue(any("one more" in t for t in texts))
        await cm.user_wrote(self.child)
        self.assertEqual(await wakes_of(self.child), 0)
        self.assertEqual((await cm.send(run_in(self.user, self.parent), to=self.child, text="after"))["delivered"], cm.WOKE)

    async def test_a_held_message_is_not_woken_again_when_a_run_ends(self):
        with patch.object(settings, "CHAT_MESSAGE_WAKES_IN_A_ROW", 0):
            await cm.send(run_in(self.user, self.parent), to=self.child, text="held")
            with patch.object(cm, "wake", new=AsyncMock()) as wake:
                await cm._late_messages(self.user, self.child)
            wake.assert_not_awaited()

    async def test_the_pair_cap_counts_both_directions_but_not_reports(self):
        await self.running(self.child)
        await self.running(self.parent)
        with patch.object(settings, "CHAT_MESSAGES_PER_PAIR_PER_HOUR", 2):
            await cm.send(run_in(self.user, self.parent), to=self.child, text="a")
            await cm.send(run_in(self.user, self.child), to=None, text="b")
            with self.assertRaises(cm.MessageError) as err:
                await cm.send(run_in(self.user, self.parent), to=self.child, text="c")
            self.assertIn("limit of 2 messages an hour", str(err.exception))
            await cm.send(run_in(self.user, self.parent), to=self.child2, text="another pair")     # another child: its own count
            await cm._report(run_in(self.user, self.child), "done", "completed")                    # a report is never refused

    async def test_a_child_removed_after_it_was_named_cannot_get_it(self):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        parent_run = run_in(self.user, self.parent)
        receiver = await cm._child(parent_run, self.child)
        row = await cm._store(self.user, cm.TO_CHILD, cm.MESSAGE, await cm.me(parent_run), receiver, "hi", [])
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, self.child)
        with self.assertRaises(cm.MessageError):
            await cm._deliver(row)


# ---------------------------------------------------------------------------------------------------------------------
# 4. background helpers
# ---------------------------------------------------------------------------------------------------------------------

class TestWhatTheReaderGets(Env):
    """2026-12-08, the frontend's findings: how a message arrived and from whom on its history row, on the live stream, and names."""

    def stream(self, execution_id):
        return [c for c in local_broker.get_shadow_buffer(execution_id).chunks_from(0) if c.get("type") == "message_received"]

    def message_rows(self, conv):
        from core.record import view
        return [r for r in view.all_messages(StreamRef.conversation(self.user, conv), with_notices=True) if r.type == "message"]

    async def test_a_message_taken_in_a_run_says_how_on_its_row_and_on_the_live_stream(self):
        from core.record.recorder import RecordWriter
        run = await self.running(self.child)
        await cm.send(run_in(self.user, self.parent), to=self.child, text="also X")
        await cm.take(run_in(self.user, self.child, ex=run.execution_id), record_sink=RecordWriter.for_conversation(self.user, self.child))
        [row] = self.message_rows(self.child)
        self.assertEqual((row.detail["how"], row.detail["direction"], row.detail["from_conversation_id"], row.detail["from_name"]),
                         (cm.NEXT_STEP, cm.TO_CHILD, self.parent, "Plan the launch"))
        [frame] = self.stream(run.execution_id)
        self.assertEqual((frame["how"], frame["from_conversation_id"], frame["execution_id"]), (cm.NEXT_STEP, self.parent, run.execution_id))
        self.assertIn("also X", frame["content"])

    async def test_a_woken_chat_says_woke_on_its_row_and_its_stream_opens_with_the_message(self):
        await cm.send(run_in(self.user, self.child), to=None, text="done")
        [row] = self.message_rows(self.parent)
        self.assertEqual((row.detail["how"], row.detail["from_conversation_id"], row.detail["kind"]), (cm.WOKE, self.child, cm.MESSAGE))
        [msg] = await rows(user_id=self.user, receiver_conversation_id=self.parent)
        [frame] = self.stream(msg.delivered_execution_id)
        self.assertEqual(frame["how"], cm.WOKE)

    async def test_a_held_message_arrives_with_the_next_turn(self):
        from core.record.recorder import RecordWriter
        with patch.object(settings, "CHAT_MESSAGE_WAKES_IN_A_ROW", 0):
            await cm.send(run_in(self.user, self.parent), to=self.child, text="held")
        await cm.take(run_in(self.user, self.child), record_sink=RecordWriter.for_conversation(self.user, self.child))
        [msg] = await rows(user_id=self.user, receiver_conversation_id=self.child)
        self.assertEqual((msg.status, msg.delivered_how), (cm.DELIVERED, cm.NEXT_TURN))
        self.assertEqual(self.message_rows(self.child)[0].detail["how"], cm.NEXT_TURN)

    async def test_a_child_not_yet_titled_is_named_by_its_card(self):
        from sqlalchemy import update
        from core.db.models import Conversation
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await db.execute(update(Conversation).where(Conversation.id == self.child).values(title=None))
            await db.commit()
        name = (await cm.me(run_in(self.user, self.child))).name
        self.assertTrue(name.startswith("job "), name)                         # the card's title (tests/test_children_unit.link)
        self.assertEqual((await cm.me(run_in(self.user, self.other))).name, "Unrelated")

    def test_message_is_accepted_for_text(self):
        from tools.default.chat_message_tools import MessageChildArgs, MessageParentArgs
        self.assertEqual(MessageParentArgs.model_validate({"message": "hi"}).text, "hi")
        self.assertEqual(MessageChildArgs.model_validate({"to": "c", "message": "go"}).text, "go")
        self.assertEqual(list(MessageParentArgs.model_json_schema()["properties"]), ["text", "paths"])   # the model is still shown text


class TestHelpers(Env):

    async def test_a_running_helper_gets_its_own_messages_and_the_chat_does_not_take_them(self):
        self.helper(self.parent, "hx-2")
        out = await cm.send(run_in(self.user, self.parent), to="hx-2", text="Narrow it to 2025.")
        self.assertEqual(out["delivered"], cm.NEXT_STEP)
        self.assertEqual(await cm.take(run_in(self.user, self.parent)), [])                    # not the chat's
        self.assertEqual(await cm.take(run_in(self.user, self.parent, mode="subagent_background", ex="hx-other")), [])
        texts = await cm.take(run_in(self.user, self.parent, mode="subagent_background", ex="hx-2"))
        self.assertIn("Narrow it to 2025.", texts[0])

    async def test_a_stopped_or_ended_helper_cannot_be_messaged(self):
        from core.db.models import ExecutionMetrics
        from core.db.session import AsyncSessionLocal
        live = self.helper(self.parent, "hx-3")
        live.token.cancelled = True
        with self.assertRaises(cm.MessageError) as err:
            await cm.send(run_in(self.user, self.parent), to="hx-3", text="hi")
        self.assertIn("stopped", str(err.exception))
        async with AsyncSessionLocal() as db:
            db.add(ExecutionMetrics(execution_id="hx-4", conversation_id=self.parent, user_id=self.user, status="completed",
                                    triggered_by="subagent_background"))
            await db.commit()
        with self.assertRaises(cm.MessageError) as err:
            await cm.send(run_in(self.user, self.parent), to="hx-4", text="hi")
        self.assertIn("has ended (completed)", str(err.exception))

    async def test_a_helper_messages_its_parent_chat(self):
        helper_run = run_in(self.user, self.parent, mode="subagent_background", ex="hx-5", caller_agent_name="researcher")
        out = await cm.send(helper_run, to=None, text="Halfway: 4 of 8 sources read.")
        self.assertEqual(out["delivered"], cm.WOKE)                                              # its chat was idle
        [row] = await rows(sender_execution_id="hx-5")
        self.assertEqual((row.sender_name, row.receiver_conversation_id), ("researcher", self.parent))
        self.assertIn('[Message from your background helper "researcher" (id hx-5)]', cm.render(row))

    async def test_when_a_helper_ends_it_reports_and_its_unread_messages_are_undeliverable(self):
        await self.running(self.parent)
        self.helper(self.parent, "hx-6")
        await cm.send(run_in(self.user, self.parent), to="hx-6", text="late")
        helper_run = run_in(self.user, self.parent, mode="subagent_background", ex="hx-6", caller_agent_name="researcher")
        await cm.after_run(helper_run, final_text="Three findings.", status="completed")
        [late] = [r for r in await rows(receiver_execution_id="hx-6")]
        self.assertEqual((late.status, late.note), (cm.UNDELIVERABLE, "the helper ended before it read it"))
        [report] = await rows(sender_execution_id="hx-6", kind=cm.REPORT)
        self.assertIn("Its run finished.", report.text)
        self.assertIn("Three findings.", report.text)
        self.assertEqual(report.status, cm.PENDING)                         # its chat has a run going: next step


# ---------------------------------------------------------------------------------------------------------------------
# 5. the end of a chat run: reports and late messages
# ---------------------------------------------------------------------------------------------------------------------

class TestEndOfRun(Env):

    async def test_the_first_run_of_a_card_reports_to_its_parent(self):
        from sqlalchemy import update
        from core.db.models import TaskSuggestion
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await db.execute(update(TaskSuggestion).where(TaskSuggestion.started_conversation_id == self.child).values(
                started_execution_id="first-run"))
            await db.commit()
        await cm.after_run(run_in(self.user, self.child, ex="first-run"), final_text="x" * (settings.CHAT_MESSAGE_REPORT_CHARS + 50),
                           status="completed")
        [report] = await rows(user_id=self.user, kind=cm.REPORT)
        self.assertEqual((report.direction, report.receiver_conversation_id, report.status, report.delivered_how),
                         (cm.TO_PARENT, self.parent, cm.DELIVERED, cm.WOKE))
        self.assertIn("read the rest with conversation_read", report.text)
        self.assertIn(".eva/scratch/chats/", report.text)
        self.assertIn('[Report from your child chat "Research"', cm.render(report))

    async def test_a_run_the_user_drives_in_the_child_does_not_report(self):
        await cm.after_run(run_in(self.user, self.child, ex="users-own-run"), final_text="hi", status="completed")
        self.assertEqual(await rows(user_id=self.user, kind=cm.REPORT), [])

    async def test_a_run_woken_by_the_parent_reports_back(self):
        await cm.send(run_in(self.user, self.parent), to=self.child, text="Summarise it in 3 lines.")
        [msg] = await rows(receiver_conversation_id=self.child)
        await self.end(msg.delivered_execution_id)
        await cm.after_run(run_in(self.user, self.child, ex=msg.delivered_execution_id), final_text="Three lines.", status="completed")
        [report] = await rows(user_id=self.user, kind=cm.REPORT)
        self.assertIn("Three lines.", report.text)

    async def test_a_parent_woken_by_a_report_does_not_report_back(self):
        await cm.send(run_in(self.user, self.child), to=None, text="done")
        [msg] = await rows(receiver_conversation_id=self.parent)
        await cm.after_run(run_in(self.user, self.parent, ex=msg.delivered_execution_id), final_text="ok", status="completed")
        self.assertEqual(await rows(user_id=self.user, kind=cm.REPORT), [])

    async def test_a_message_that_arrived_while_the_run_ended_wakes_the_chat(self):
        run = await self.running(self.child)
        await cm.send(run_in(self.user, self.parent), to=self.child, text="just in time")
        await self.end(run.execution_id)                                     # the run ended without another step
        await cm.after_run(run_in(self.user, self.child, ex=run.execution_id), final_text="", status="completed")
        [row] = await rows(receiver_conversation_id=self.child)
        self.assertEqual((row.status, row.delivered_how), (cm.DELIVERED, cm.WOKE))

    async def test_a_daemon_run_does_nothing(self):
        with patch.object(cm, "_report", new=AsyncMock()) as report:
            await cm.after_run(run_in(self.user, self.child, mode="daemon"), final_text="x")
        report.assert_not_awaited()

    async def test_the_final_answer_is_read_from_the_record(self):
        from core.record.recorder import RecordWriter
        w = RecordWriter.for_conversation(self.user, self.child, execution_id="run-9")
        await w.user_message("go")
        await w.model_call({"provider": "p", "model": "m", "text": "first"})
        await w.model_call({"provider": "p", "model": "m", "text": "the answer"})
        self.assertEqual(cm.final_text_of(self.user, self.child, None, "run-9"), "the answer")
        self.assertEqual(cm.final_text_of(self.user, self.child, None, "another-run"), "")


# ---------------------------------------------------------------------------------------------------------------------
# 6. the agent loop takes waiting messages before each model call
# ---------------------------------------------------------------------------------------------------------------------

class TestTheLoop(unittest.IsolatedAsyncioTestCase):

    def agent(self, receives):
        from core.agent_engine import AgentEngine
        from core.types import TextChunk, ToolCallChunk, ToolExecutionResult, ToolExecutionStatus
        handler = MagicMock()
        handler.tool_classes = {}
        dispatcher = MagicMock()
        dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(status=ToolExecutionStatus.SUCCESS, output={"ok": 1},
                                                                             metadata=None))
        with patch("core.agent_engine.create_provider_handler", return_value=handler):
            agent = AgentEngine(provider="p", api_key="k", model="m", reasoning=None, dispatcher=dispatcher)
        agent.execution = SimpleNamespace(user_id="u", conversation_id="c", execution_mode="conversational", execution_id="e",
                                          cancel_token=SimpleNamespace(cancelled=False), status="running")
        agent.receives_messages = receives
        seen = []
        state = {"n": 0}

        def create_message(*args, **kwargs):
            msgs = kwargs.get("messages") or next(a for a in args if isinstance(a, list))
            seen.append([dict(m) for m in msgs])
            state["n"] += 1

            async def gen(*_a, **_k):
                if state["n"] == 1:
                    yield ToolCallChunk(tool_name="list_files", arguments={"path": "."}, call_id="c1")
                else:
                    yield TextChunk(content="done")
            return gen()
        handler.create_message = create_message
        return agent, seen

    async def test_a_message_waiting_after_a_tool_round_reaches_the_next_model_call(self):
        agent, seen = self.agent(True)
        take = AsyncMock(side_effect=[[], ["[Message from your parent chat \"P\"]\n\nstop at 3"], []])
        with patch.object(cm, "take", new=take):
            async for _ in agent.call(messages=[{"role": "user", "content": "hi"}], stream=True):
                pass
        self.assertGreaterEqual(take.await_count, 2)
        self.assertFalse(any("stop at 3" in str(m.get("content")) for m in seen[0]))
        self.assertTrue(any(m.get("role") == "user" and "stop at 3" in str(m.get("content")) for m in seen[1]))

    async def test_an_engine_that_is_not_the_receiver_never_takes(self):
        agent, _seen = self.agent(False)
        take = AsyncMock(return_value=["x"])
        with patch.object(cm, "take", new=take):
            async for _ in agent.call(messages=[{"role": "user", "content": "hi"}], stream=True):
                pass
        take.assert_not_awaited()

    def test_the_default_is_not_a_receiver(self):
        from core.agent_engine import AgentEngine
        with patch("core.agent_engine.create_provider_handler", return_value=MagicMock(tool_classes={})):
            self.assertFalse(AgentEngine(provider="p", api_key="k", model="m", reasoning=None, dispatcher=MagicMock()).receives_messages)


# ---------------------------------------------------------------------------------------------------------------------
# 7. the tools, and who gets them
# ---------------------------------------------------------------------------------------------------------------------

class TestTheTools(Env):

    def tool(self, name, execution):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        t = DefaultToolRegistry.all()[name]()
        t.execution, t.call_id = execution, "call-1"
        return t

    async def test_both_are_for_chats_and_never_for_daemons_or_helpers_by_default(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        for name in ("message_parent", "message_child"):
            self.assertTrue(DefaultToolRegistry.all()[name].interactive_only, name)
        chat_tools = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False).tools
        self.assertTrue({"message_parent", "message_child"} <= set(chat_tools))
        unattended = UserToolRegistry(default_tools=True, progressive=False).tools                # a daemon's or a helper's
        self.assertFalse({"message_parent", "message_child"} & set(unattended))

    async def test_message_parent_and_child_through_the_tools(self):
        await self.running(self.parent)
        out = (await self.tool("message_parent", run_in(self.user, self.child)).run({"text": "a question"})).result
        self.assertEqual((out["sent"], out["delivered"], out["to"]), (True, cm.NEXT_STEP, "Plan the launch"))
        out = (await self.tool("message_child", run_in(self.user, self.parent)).run({"to": self.child, "text": "go on"})).result
        self.assertEqual(out["delivered"], cm.WOKE)
        err = (await self.tool("message_child", run_in(self.user, self.parent)).run({"to": "", "text": "x"})).result
        self.assertIn("list_children", err["error"])
        err = (await self.tool("message_child", run_in(self.user, self.parent)).run({"to": self.other, "text": "x"})).result
        self.assertTrue(err["error"].startswith("message_child: not one of your children"))
        err = (await self.tool("message_parent", run_in(self.user, self.other)).run({"text": "x"})).result
        self.assertIn("no parent", err["error"])

    async def test_list_children_shows_running_helpers_with_their_ids(self):
        self.helper(self.parent, "hx-7", name="scout")
        out = (await self.tool("list_children", run_in(self.user, self.parent)).run({})).result
        self.assertEqual(out["background_helpers"], [{"execution_id": "hx-7", "agent_name": "scout", "task": "look things up"}])
        lonely = (await self.tool("list_children", run_in(self.user, self.other)).run({})).result
        self.assertEqual(lonely["background_helpers"], [])

    async def test_a_background_helper_gets_message_parent_and_is_a_receiver_and_one_inside_the_run_does_not(self):
        from tests.test_delegation_thread_unit import PLAN, make_execution, say
        from config.settings import set_user_session
        from tools.default.delegate_tool import DelegateToAgentTool
        from core.tools.loader import load_all_tools
        load_all_tools()
        user = f"hd{uuid.uuid4().hex[:8]}"
        parent = await make_execution(user, mode="conversational")
        seen = []

        class Engine:
            def __init__(self, **kw):
                self.kw = kw
                self.receives_messages = False
                seen.append(self)

            async def call(self, messages, stream=True):
                yield say("done")

        set_user_session(user, provider="openai", model="gpt-x")
        with patch("core.providers.usability.resolve_child_target", return_value=PLAN), patch("core.agent_engine.AgentEngine", Engine), \
                patch("core.chat_messages.after_run", new=AsyncMock()) as after:
            for background in (False, True):
                tool = DelegateToAgentTool()
                tool.execution, tool.call_id = parent, f"call-{background}"
                await tool.run({"agent_name": "scribe", "task": "write it", "background": background})
            await asyncio.sleep(0.2)
        inside, bg = seen
        self.assertEqual(after.await_count, 1)                                   # only the background helper reports at its end
        ended = after.await_args.args[0]
        self.assertEqual((ended.execution_mode, after.await_args.kwargs["status"]), ("subagent_background", "completed"))
        self.assertNotIn("message_parent", inside.kw["tools"].tools)
        self.assertFalse(inside.receives_messages)
        self.assertIn("message_parent", bg.kw["tools"].tools)
        self.assertTrue(bg.receives_messages)


# ---------------------------------------------------------------------------------------------------------------------
# 8. the record, the user's own message, deletes and retention
# ---------------------------------------------------------------------------------------------------------------------

class TestAround(Env):

    async def test_the_rows_say_message_and_a_message_taken_mid_run_is_not_a_turn(self):
        from core.record import view
        from core.record.recorder import RecordWriter
        from core.record.store import NON_TURN_SUBTYPES
        self.assertIn(cm.SUBTYPE_IN_RUN, NON_TURN_SUBTYPES)
        self.assertNotIn(cm.SUBTYPE_WAKE, NON_TURN_SUBTYPES)                # a woken turn is a turn (rewind goes back to it)
        w = RecordWriter.for_conversation(self.user, self.child)
        await w.user_message("hello")
        await w.user_message("[Message from your parent chat]", subtype=cm.SUBTYPE_IN_RUN)
        await w.user_message("[Message from your parent chat] woke", subtype=cm.SUBTYPE_WAKE)
        types = [r.type for r in view.all_messages(StreamRef.conversation(self.user, self.child), with_notices=True) if r.role == "user"]
        self.assertEqual(types, [None, "message", "message"])

    async def test_the_users_own_message_starts_the_wake_count_again(self):
        from tests.test_chat_submit_unit import _Case
        self.assertTrue(hasattr(_Case, "post"))
        from core.chat import submit
        with patch.object(cm, "user_wrote", new=AsyncMock()) as wrote, \
                patch.object(submit, "check_provider_ready", return_value={"provider": "p", "model": "m"}), \
                patch.object(submit, "ensure_project_accepts_messages", new=AsyncMock()), \
                patch.object(submit, "ensure_no_active_execution", new=AsyncMock()), \
                patch.object(submit, "apply_prompt_policies", new=AsyncMock(side_effect=lambda m, **k: m)), \
                patch.object(submit.intent_router, "route", new=AsyncMock(return_value=SimpleNamespace(value="conversational"))), \
                patch.object(redis_execution_registry, "enqueue_job", new=AsyncMock()):
            from core.db.session import AsyncSessionLocal
            async with AsyncSessionLocal() as db:
                await submit.submit_chat(db, user_id=self.user, session_id="", message="hi", conversation_id=self.child)
        wrote.assert_awaited_once_with(self.child)

    async def test_deleting_a_chat_deletes_its_messages_and_deleting_all_deletes_every_one(self):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        await self.running(self.parent)
        await self.running(self.child2)
        await cm.send(run_in(self.user, self.child), to=None, text="from child")
        await cm.send(run_in(self.user, self.parent), to=self.child2, text="to child2")
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, self.child)
        self.assertEqual([r.text for r in await rows(user_id=self.user)], ["to child2"])
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_all_conversations_for_user(db, self.user)
        self.assertEqual(await rows(user_id=self.user), [])

    async def test_old_settled_rows_are_purged_and_pending_ones_kept(self):
        await self.running(self.parent)
        await cm.send(run_in(self.user, self.child), to=None, text="pending")
        await cm.send(run_in(self.user, self.parent), to=self.child2, text="woke")
        later = datetime.now(timezone.utc) + timedelta(days=settings.CHAT_MESSAGES_KEEP_DAYS + 1)
        self.assertGreaterEqual(await cm.purge_old(later), 1)
        self.assertEqual([r.text for r in await rows(user_id=self.user)], ["pending"])

    async def test_the_end_of_a_chat_run_calls_the_message_hook_with_its_final_answer(self):
        from core.execution import worker_finalize as wf
        from core.execution.models import ExecutionStatus
        execution = SimpleNamespace(status=ExecutionStatus.COMPLETED, project_workspace=None)
        for mode, expected in (("conversational", 1), ("plan_execute", 1), ("daemon", 0)):
            with self.subTest(mode=mode),                     patch.object(wf, "_flush_metrics", new=AsyncMock()),                     patch.object(wf.memory_extractor, "extract_and_store", new=AsyncMock()),                     patch.object(wf.title_generator, "generate_and_save", new=AsyncMock()),                     patch.object(cm, "final_text_of", return_value="the answer"),                     patch.object(cm, "after_run", new=AsyncMock()) as after:
                await wf._finalize_execution(execution_id="e1", execution=execution, conversation_id="c1", user_id="u1",
                                             execution_mode=mode, session={}, resolved_project_id=None, project_status=None,
                                             captured_context={}, first_tool_step_msg_id=[])
                await asyncio.sleep(0)
                self.assertEqual(after.await_count, expected)
                if expected:
                    self.assertEqual(after.await_args.kwargs["final_text"], "the answer")

    async def test_the_daily_pass_runs_the_purge(self):
        from core.tasks import cleanup
        with patch.object(cm, "purge_old", new=AsyncMock(return_value=4)):
            self.assertEqual(await cleanup._purge_chat_messages(), {"chat_messages_purged": 4})


if __name__ == "__main__":
    unittest.main()


class TestFoundLive20261209(Env):
    """The frontend's live check of 2026-12-09: the record's order when a later message wakes a chat, and a paused chat resumed by a message."""

    async def test_a_wake_starts_with_the_oldest_waiting_message_so_the_record_keeps_their_order(self):
        run = await self.running(self.parent)
        first = await cm.send(run_in(self.user, self.child), to=None, text="the count is 0")      # the parent's run is going: waits
        self.assertEqual(first["delivered"], cm.NEXT_STEP)
        await self.end(run.execution_id)                                     # the run ended without taking it
        later = await cm.send(run_in(self.user, self.child2), to=None, text="report: finished")
        self.assertEqual(later["delivered"], cm.WOKE)
        old, new = await rows(receiver_conversation_id=self.parent)
        self.assertEqual((old.text, old.status, old.delivered_how), ("the count is 0", cm.DELIVERED, cm.WOKE))
        self.assertEqual(new.status, cm.PENDING)                             # the woken run takes it at its first step, after the first
        woken = SimpleNamespace(user_id=self.user, conversation_id=self.parent, execution_id=old.delivered_execution_id,
                                execution_mode="conversational", caller_agent_name=None)
        sink = SimpleNamespace(user_message=AsyncMock())
        self.assertEqual(len(await cm.take(woken, record_sink=sink)), 1)
        user_recs = [r["canon"]["content"] for r in records(self.user, self.parent) if r.get("kind") == "user"]
        self.assertIn("the count is 0", user_recs[-1])
        self.assertIn("report: finished", sink.user_message.await_args.args[0])

    async def test_a_chat_paused_on_a_wakeup_is_resumed_by_a_message_not_woken_beside_it(self):
        from core.db.models import ScheduledWakeup
        from core.db.session import AsyncSessionLocal
        paused = await execution_registry.create_execution_record(conversation_id=self.parent, user_id=self.user, session_id="",
                                                                  execution_mode="plan_execute")
        await self.end(paused.execution_id)                                  # paused: no run going in the chat
        async with AsyncSessionLocal() as db:
            db.add(ScheduledWakeup(execution_id=paused.execution_id, conversation_id=self.parent, user_id=self.user,
                                   wake_at=cm._now(), reason="wait for the helper's count", status="pending"))
            await db.commit()
        resolved = []

        async def fake_resolve(row):
            resolved.append(row.reason)
            return "ex-resumed"
        with patch("core.execution.wakeup_scheduler.resolve_wakeup_row", new=fake_resolve):
            out = await cm.send(run_in(self.user, self.child), to=None, text="the count is 0")
        self.assertEqual(out["delivered"], cm.WOKE)
        self.assertEqual(resolved, ["wait for the helper's count"])          # the paused run continues now, with its reason
        [row] = await rows(receiver_conversation_id=self.parent)
        self.assertEqual(row.status, cm.PENDING)                             # it takes the message at its first step
        self.assertFalse([r for r in records(self.user, self.parent) if r.get("subtype") == cm.SUBTYPE_WAKE])   # no separate turn
