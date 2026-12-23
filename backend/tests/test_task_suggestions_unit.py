"""
Suggest a task (2026-12-06, slice 1 of the project-manager plan): core/task_suggestions.py, the two tools, api/task_suggestions.py.

The model offers a piece of work as a card (suggest_task) and goes on; the user starts it as a new chat or dismisses it; the model may
withdraw a stale one. Nothing starts without the user's click. Tested on the real test database, the real dispatcher and the real record:
what is checked, the limits, the one-winner start, the refusals that put the card back, what reaches the chat stream, the app-wide feed
and the history, and the rewind (a card offered in a cut turn is withdrawn; undoing the rewind opens it again).
"""
from __future__ import annotations

import asyncio
import json
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from sqlalchemy import select, update

import config.settings as settings
from api import task_suggestions as api
from core import task_suggestions as cards
from core.broker import local_broker
from core.db.models import Conversation, TaskSuggestion, User
from core.db.repository import DBRepo, ProjectRepo
from core.db.session import AsyncSessionLocal
from core.execution import execution_registry
from core.execution.intent_router import intent_router
from core.execution.redis_registry import redis_execution_registry
from core.record import context as record_context
from core.record import view
from core.record.recorder import RecordWriter
from core.restore import rewind
from tests.restore_support import RestoreEnv


def offer(**over):
    base = dict(title="Fix the date parsing", description="import.py rejects ISO dates with a zone", prompt="Open import.py and make parse_date accept '2026-12-06T10:00:00+05:30'.")
    base.update(over)
    return base


# ---------------------------------------------------------------------------------------------------------------------
# 1. what the model writes
# ---------------------------------------------------------------------------------------------------------------------

class TestTheTextIsChecked(unittest.TestCase):

    def test_a_good_offer_is_kept_whole(self):
        self.assertEqual(cards.normalise("Fix it", "why", "Do the thing.\n\nThen another."), ("Fix it", "why", "Do the thing.\n\nThen another."))

    def test_title_and_description_are_one_clean_line_and_the_prompt_keeps_its_paragraphs(self):
        t, d, p = cards.normalise("  Fix \n the   thing\x00 ", "a\tb\nc", "line one   \r\n\r\n\r\n\r\nline  two\x07  ")
        self.assertEqual((t, d), ("Fix the thing", "a b c"))
        self.assertEqual(p, "line one\n\nline two")

    def test_each_refusal_says_what_to_change(self):
        L = settings
        cases = [
            (dict(title=""), "'title' is empty"),
            (dict(title="   "), "'title' is empty"),
            (dict(title="x" * (L.TASK_SUGGESTION_TITLE_MAX + 1)), f"limit is {L.TASK_SUGGESTION_TITLE_MAX}"),
            (dict(prompt=""), "'prompt' is empty"),
            (dict(prompt=None), "'prompt' is empty"),
            (dict(prompt="x" * (L.TASK_SUGGESTION_PROMPT_MAX + 1)), f"limit is {L.TASK_SUGGESTION_PROMPT_MAX}"),
            (dict(description="x" * (L.TASK_SUGGESTION_DESCRIPTION_MAX + 1)), f"limit is {L.TASK_SUGGESTION_DESCRIPTION_MAX}"),
        ]
        for over, text in cases:
            with self.subTest(over=list(over)), self.assertRaises(cards.SuggestionError) as err:
                cards.normalise(**{**offer(), **over})
            self.assertIn(text, str(err.exception))

    def test_the_limits_themselves_are_allowed(self):
        cards.normalise("t" * settings.TASK_SUGGESTION_TITLE_MAX, "d" * settings.TASK_SUGGESTION_DESCRIPTION_MAX, "p" * settings.TASK_SUGGESTION_PROMPT_MAX)

    def test_the_same_offer_written_again_has_the_same_fingerprint(self):
        a = cards.fingerprint("Fix  the Thing", "Do   it\nnow")
        self.assertEqual(a, cards.fingerprint("fix the thing", "DO IT NOW"))
        self.assertNotEqual(a, cards.fingerprint("fix the thing", "do it later"))
        self.assertNotEqual(a, cards.fingerprint("fix the other thing", "do it now"))


# ---------------------------------------------------------------------------------------------------------------------
# 2. the cards and their limits
# ---------------------------------------------------------------------------------------------------------------------

class Env(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = f"ts-{uuid.uuid4().hex[:8]}"
        self.conv = f"conv-{uuid.uuid4().hex[:8]}"
        self.ex = f"ex-{uuid.uuid4().hex[:8]}"          # the test database is shared by the whole run: every test has its own run
        self.events = []

        async def publish(user_id, payload):
            self.events.append((user_id, payload))
        p = patch.object(local_broker, "publish_event", new=publish)
        p.start()
        self.addCleanup(p.stop)

    async def make(self, **over):
        args = dict(user_id=self.user, conversation_id=self.conv, execution_id=self.ex, project_id=None, **offer())
        args.update(over)
        return await cards.create(**args)

    async def row(self, suggestion_id):
        async with AsyncSessionLocal() as db:
            return await db.get(TaskSuggestion, suggestion_id)

    async def age(self, suggestion_id, **delta):
        async with AsyncSessionLocal() as db:
            await db.execute(update(TaskSuggestion).where(TaskSuggestion.id == suggestion_id).values(**delta))
            await db.commit()

    def feed(self, name):
        return [p for _u, p in self.events if p.get("event") == name]


class TestMakingACard(Env):

    async def test_a_new_offer_is_open_and_complete(self):
        card, repeated = await self.make(project_id="proj-1")
        self.assertFalse(repeated)
        self.assertEqual((card["status"], card["title"], card["conversation_id"], card["execution_id"], card["project_id"]),
                         ("open", "Fix the date parsing", self.conv, self.ex, "proj-1"))
        self.assertTrue(card["prompt"].startswith("Open import.py"))
        self.assertIsNone(card["resolved_at"])
        self.assertTrue(card["created_at"])

    async def test_the_same_open_offer_is_not_repeated(self):
        first, _ = await self.make()
        second, repeated = await self.make(title="  fix the DATE parsing ", prompt=offer()["prompt"].upper())
        self.assertTrue(repeated)
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(len(await cards.open_in_conversation(self.user, self.conv)), 1)

    async def test_a_repeat_is_only_a_repeat_while_the_first_is_open(self):
        first, _ = await self.make()
        await cards.dismiss(first["id"], user_id=self.user)
        again, repeated = await self.make()
        self.assertFalse(repeated)
        self.assertNotEqual(again["id"], first["id"])

    async def test_the_same_offer_from_another_user_is_never_a_repeat(self):
        mine, _ = await self.make()
        theirs, repeated = await self.make(user_id=f"other-{uuid.uuid4().hex[:6]}", execution_id=f"ex-{uuid.uuid4().hex[:6]}")
        self.assertFalse(repeated)
        self.assertNotEqual(theirs["id"], mine["id"])

    async def test_the_same_offer_in_another_chat_is_a_new_card(self):
        first, _ = await self.make()
        other, repeated = await self.make(conversation_id=f"conv-{uuid.uuid4().hex[:6]}")
        self.assertFalse(repeated)
        self.assertNotEqual(first["id"], other["id"])

    async def test_one_run_may_make_only_so_many(self):
        for i in range(settings.TASK_SUGGESTIONS_PER_RUN):
            await self.make(title=f"task {i}", prompt=f"do {i}")
        with self.assertRaises(cards.SuggestionError) as err:
            await self.make(title="one too many", prompt="x")
        self.assertEqual(err.exception.reason, "per_run_limit")
        self.assertIn("in your reply", str(err.exception))
        await self.make(title="a later run may", prompt="y", execution_id="ex-2")           # another run: its own allowance

    async def test_withdrawing_does_not_buy_the_run_more_offers(self):
        made = [await self.make(title=f"task {i}", prompt=f"do {i}") for i in range(settings.TASK_SUGGESTIONS_PER_RUN)]
        await cards.withdraw(made[0][0]["id"], user_id=self.user, conversation_id=self.conv, note="stale")
        with self.assertRaises(cards.SuggestionError) as err:
            await self.make(title="again", prompt="z")
        self.assertEqual(err.exception.reason, "per_run_limit")

    async def test_a_chat_may_hold_only_so_many_open_cards(self):
        with patch.object(settings, "TASK_SUGGESTIONS_OPEN_PER_CONVERSATION", 2), patch.object(settings, "TASK_SUGGESTIONS_PER_RUN", 99):
            a, _ = await self.make(title="a", prompt="a")
            await self.make(title="b", prompt="b")
            with self.assertRaises(cards.SuggestionError) as err:
                await self.make(title="c", prompt="c")
            self.assertEqual(err.exception.reason, "open_in_chat_limit")
            self.assertIn("withdraw_task_suggestion", str(err.exception))
            await cards.dismiss(a["id"], user_id=self.user)                                  # one is settled: room again
            await self.make(title="c", prompt="c")

    async def test_a_user_may_hold_only_so_many_open_cards_overall(self):
        with patch.object(settings, "TASK_SUGGESTIONS_OPEN_PER_USER", 2), patch.object(settings, "TASK_SUGGESTIONS_PER_RUN", 99):
            await self.make(conversation_id="c1", title="a", prompt="a")
            await self.make(conversation_id="c2", title="b", prompt="b")
            with self.assertRaises(cards.SuggestionError) as err:
                await self.make(conversation_id="c3", title="c", prompt="c")
            self.assertEqual(err.exception.reason, "open_for_user_limit")

    async def test_the_limits_are_per_user(self):
        with patch.object(settings, "TASK_SUGGESTIONS_OPEN_PER_USER", 1):
            await self.make(title="a", prompt="a")
            await self.make(user_id=f"other-{uuid.uuid4().hex[:6]}", conversation_id="elsewhere", title="a", prompt="a", execution_id="ex-9")

    async def test_bad_text_makes_no_card(self):
        with self.assertRaises(cards.SuggestionError):
            await self.make(title="")
        self.assertEqual(await cards.open_in_conversation(self.user, self.conv), [])


class TestChangingACard(Env):

    async def test_dismiss_closes_it_once_and_only_for_its_owner(self):
        card, _ = await self.make()
        self.assertIsNone(await cards.dismiss(card["id"], user_id="somebody-else"))
        self.assertEqual((await self.row(card["id"])).status, "open")
        done = await cards.dismiss(card["id"], user_id=self.user)
        self.assertEqual((done["status"], done["resolved_by"]), ("dismissed", "user"))
        self.assertIsNotNone(done["resolved_at"])
        self.assertIsNone(await cards.dismiss(card["id"], user_id=self.user))              # already closed

    async def test_the_model_withdraws_only_its_own_chats_open_cards(self):
        card, _ = await self.make()
        self.assertIsNone(await cards.withdraw(card["id"], user_id=self.user, conversation_id="another-chat", note="x"))
        self.assertIsNone(await cards.withdraw(card["id"], user_id="somebody-else", conversation_id=self.conv, note="x"))
        done = await cards.withdraw(card["id"], user_id=self.user, conversation_id=self.conv, note="  fixed\nalready  ")
        self.assertEqual((done["status"], done["resolved_by"], done["resolution_note"]), ("withdrawn", "model", "fixed already"))
        self.assertIsNone(await cards.withdraw(card["id"], user_id=self.user, conversation_id=self.conv, note="again"))

    async def test_a_started_card_cannot_be_withdrawn_or_dismissed(self):
        card, _ = await self.make()
        self.assertIsNotNone(await cards.claim_for_start(card["id"], user_id=self.user))
        self.assertIsNone(await cards.withdraw(card["id"], user_id=self.user, conversation_id=self.conv, note="x"))
        self.assertIsNone(await cards.dismiss(card["id"], user_id=self.user))

    async def test_only_one_of_two_clicks_wins(self):
        card, _ = await self.make()
        results = await asyncio.gather(*[cards.claim_for_start(card["id"], user_id=self.user) for _ in range(5)])
        self.assertEqual(len([r for r in results if r is not None]), 1)

    async def test_a_start_that_could_not_happen_puts_the_card_back(self):
        card, _ = await self.make()
        await cards.claim_for_start(card["id"], user_id=self.user)
        await cards.release_claim(card["id"], user_id=self.user)
        row = await self.row(card["id"])
        self.assertEqual((row.status, row.resolved_at, row.resolved_by), ("open", None, None))

    async def test_a_card_that_became_a_chat_is_not_put_back(self):
        card, _ = await self.make()
        await cards.claim_for_start(card["id"], user_id=self.user)
        await cards.started(card["id"], conversation_id="child", execution_id="ex-child")
        await cards.release_claim(card["id"], user_id=self.user)
        row = await self.row(card["id"])
        self.assertEqual((row.status, row.started_conversation_id, row.started_execution_id), ("started", "child", "ex-child"))

    async def test_release_only_touches_its_owners_card(self):
        card, _ = await self.make()
        await cards.claim_for_start(card["id"], user_id=self.user)
        await cards.release_claim(card["id"], user_id="somebody-else")
        self.assertEqual((await self.row(card["id"])).status, "started")


class TestReadingCards(Env):

    async def test_the_list_is_open_cards_newest_first_without_prompts(self):
        a, _ = await self.make(title="a", prompt="a")
        await asyncio.sleep(0.01)
        b, _ = await self.make(title="b", prompt="b")
        got = await cards.list_for_user(self.user)
        self.assertEqual([c["title"] for c in got], ["b", "a"])
        self.assertTrue(all("prompt" not in c for c in got))

    async def test_status_filters(self):
        a, _ = await self.make(title="a", prompt="a")
        b, _ = await self.make(title="b", prompt="b")
        await cards.dismiss(b["id"], user_id=self.user)
        self.assertEqual([c["title"] for c in await cards.list_for_user(self.user)], ["a"])
        self.assertEqual([c["title"] for c in await cards.list_for_user(self.user, status=["dismissed"])], ["b"])
        self.assertEqual(len(await cards.list_for_user(self.user, status=["open", "dismissed"])), 2)

    async def test_conversation_project_and_child_filters(self):
        a, _ = await self.make(conversation_id="c-one", project_id="p-one", title="a", prompt="a")
        b, _ = await self.make(conversation_id="c-two", project_id="p-two", title="b", prompt="b")
        self.assertEqual([c["title"] for c in await cards.list_for_user(self.user, conversation_id="c-one")], ["a"])
        self.assertEqual([c["title"] for c in await cards.list_for_user(self.user, project_id="p-two")], ["b"])
        await cards.claim_for_start(b["id"], user_id=self.user)
        await cards.started(b["id"], conversation_id="child-b", execution_id=None)
        found = await cards.list_for_user(self.user, status=["started"], started_conversation_id="child-b")
        self.assertEqual([(c["title"], c["conversation_id"]) for c in found], [("b", "c-two")])          # the parent of a chat
        await cards.claim_for_start(a["id"], user_id=self.user)
        await cards.started(a["id"], conversation_id="child-a", execution_id=None)
        both = await cards.list_for_user(self.user, status=["started"])
        self.assertEqual(len(both), 2)                                                                  # without the filter both are listed
        self.assertEqual([c["title"] for c in await cards.list_for_user(self.user, status=["started"], started_conversation_id="child-a")], ["a"])

    async def test_a_user_sees_only_their_own(self):
        a, _ = await self.make()
        self.assertEqual(await cards.list_for_user("somebody-else"), [])
        self.assertIsNone(await cards.get(a["id"], user_id="somebody-else"))
        self.assertEqual((await cards.get(a["id"], user_id=self.user))["prompt"], offer()["prompt"])

    async def test_the_limit_is_kept(self):
        with patch.object(settings, "TASK_SUGGESTIONS_PER_RUN", 99):
            for i in range(4):
                await self.make(title=f"t{i}", prompt=f"p{i}")
        self.assertEqual(len(await cards.list_for_user(self.user, limit=3)), 3)


class TestHousekeeping(Env):

    async def test_an_open_card_nobody_acted_on_expires(self):
        card, _ = await self.make()
        await self.age(card["id"], created_at=datetime.now(timezone.utc) - timedelta(days=settings.TASK_SUGGESTION_OPEN_DAYS + 1))
        self.assertEqual(await cards.list_for_user(self.user), [])
        row = await self.row(card["id"])
        self.assertEqual((row.status, row.resolved_by), ("expired", "expired"))

    async def test_a_young_open_card_stays(self):
        card, _ = await self.make()
        await self.age(card["id"], created_at=datetime.now(timezone.utc) - timedelta(days=settings.TASK_SUGGESTION_OPEN_DAYS - 1))
        self.assertEqual(len(await cards.list_for_user(self.user)), 1)

    async def test_an_old_resolved_card_is_deleted_and_a_recent_one_is_kept(self):
        old, _ = await self.make(title="old", prompt="old")
        new, _ = await self.make(title="new", prompt="new")
        await cards.dismiss(old["id"], user_id=self.user)
        await cards.dismiss(new["id"], user_id=self.user)
        await self.age(old["id"], resolved_at=datetime.now(timezone.utc) - timedelta(days=settings.TASK_SUGGESTIONS_KEEP_DAYS + 1))
        await cards.list_for_user(self.user)
        self.assertIsNone(await self.row(old["id"]))
        self.assertIsNotNone(await self.row(new["id"]))

    async def test_housekeeping_never_touches_another_users_cards(self):
        mine, _ = await self.make()
        other = f"other-{uuid.uuid4().hex[:6]}"
        theirs, _ = await self.make(user_id=other, conversation_id="theirs", execution_id="ex-t")
        await self.age(theirs["id"], created_at=datetime.now(timezone.utc) - timedelta(days=60))
        await cards.list_for_user(self.user)
        self.assertEqual((await self.row(theirs["id"])).status, "open")
        self.assertEqual((await self.row(mine["id"])).status, "open")

    async def test_making_a_card_first_clears_the_stale_ones_that_would_block_it(self):
        with patch.object(settings, "TASK_SUGGESTIONS_OPEN_PER_CONVERSATION", 1), patch.object(settings, "TASK_SUGGESTIONS_PER_RUN", 99):
            old, _ = await self.make(title="old", prompt="old")
            await self.age(old["id"], created_at=datetime.now(timezone.utc) - timedelta(days=settings.TASK_SUGGESTION_OPEN_DAYS + 1))
            fresh, repeated = await self.make(title="fresh", prompt="fresh")             # the stale card expires first, so it does not fill the chat
            self.assertFalse(repeated)
            self.assertEqual((await self.row(old["id"])).status, "expired")

    async def test_an_old_open_card_is_expired_not_deleted_even_when_open_outlasts_keep(self):
        with patch.object(settings, "TASK_SUGGESTION_OPEN_DAYS", 60), patch.object(settings, "TASK_SUGGESTIONS_KEEP_DAYS", 30):
            card, _ = await self.make()
            await self.age(card["id"], created_at=datetime.now(timezone.utc) - timedelta(days=40))
            await cards.list_for_user(self.user)
            self.assertEqual((await self.row(card["id"])).status, "open")               # only a settled card is ever deleted

    async def test_one_users_clean_up_never_deletes_another_users_settled_card(self):
        other = f"other-{uuid.uuid4().hex[:6]}"
        theirs, _ = await self.make(user_id=other, conversation_id="theirs", execution_id=f"ex-{uuid.uuid4().hex[:6]}")
        await cards.dismiss(theirs["id"], user_id=other)
        await self.age(theirs["id"], resolved_at=datetime.now(timezone.utc) - timedelta(days=settings.TASK_SUGGESTIONS_KEEP_DAYS + 5))
        await cards.list_for_user(self.user)                                            # this user's sweep
        self.assertIsNotNone(await self.row(theirs["id"]))
        await cards.list_for_user(other)                                                # their own sweep does delete it
        self.assertIsNone(await self.row(theirs["id"]))

    async def test_a_deleted_conversation_takes_its_cards_with_it(self):
        async with AsyncSessionLocal() as db:
            conv = await DBRepo.create_conversation(db, user_id=self.user, title="t")
        card, _ = await self.make(conversation_id=conv.id)
        keep, _ = await self.make(conversation_id="another", title="k", prompt="k")
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, conv.id)
        self.assertIsNone(await self.row(card["id"]))
        self.assertIsNotNone(await self.row(keep["id"]))

    async def test_deleting_all_conversations_takes_their_cards_too(self):
        async with AsyncSessionLocal() as db:
            conv = await DBRepo.create_conversation(db, user_id=self.user, title="t")
        card, _ = await self.make(conversation_id=conv.id)
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_all_conversations_for_user(db, self.user)
        self.assertIsNone(await self.row(card["id"]))


# ---------------------------------------------------------------------------------------------------------------------
# 3. the tools
# ---------------------------------------------------------------------------------------------------------------------

class ToolEnv(Env):
    """A run with a record and the two tools, for the tests that call them."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.writer = RecordWriter.for_conversation(self.user, self.conv)
        await self.writer.user_message("go")
        token = record_context.set_current(self.writer)
        self.addCleanup(record_context.reset, token)
        self.execution = SimpleNamespace(execution_id=f"ex-{uuid.uuid4().hex[:6]}", user_id=self.user, conversation_id=self.conv,
                                         execution_mode="conversational", parent_project_id="proj-9")

    def tool(self, name):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        t = DefaultToolRegistry.all()[name]()
        t.execution = self.execution
        return t


class TestTheTools(ToolEnv):

    async def test_a_suggestion_is_saved_announced_and_the_model_is_told_to_carry_on(self):
        out = (await self.tool("suggest_task").run(offer())).result
        self.assertEqual(out["status"], "suggested")
        self.assertIn("Do not wait", out["note"])
        self.assertIn("do the work yourself", out["note"])
        saved = await cards.get(out["suggestion_id"], user_id=self.user)
        self.assertEqual((saved["status"], saved["project_id"], saved["execution_id"]), ("open", "proj-9", self.execution.execution_id))
        self.assertEqual(len(self.feed("task.suggested")), 1)

    async def test_it_never_blocks_the_run(self):
        # unlike ask_user: no gate, no status change, it returns at once
        self.execution.status = "running"
        await asyncio.wait_for(self.tool("suggest_task").run(offer()), 5)
        self.assertEqual(self.execution.status, "running")

    async def test_a_repeat_is_reported_not_made_again_or_announced_again(self):
        t = self.tool("suggest_task")
        first = (await t.run(offer())).result
        again = (await t.run(offer())).result
        self.assertEqual((again["status"], again["suggestion_id"]), ("already_suggested", first["suggestion_id"]))
        self.assertIn("Do not suggest it again", again["note"])
        self.assertEqual(len(self.feed("task.suggested")), 1)

    async def test_bad_input_is_an_error_result_not_a_crash(self):
        out = (await self.tool("suggest_task").run(offer(title=""))).result
        self.assertIn("'title' is empty", out["error"])
        self.assertEqual(self.feed("task.suggested"), [])

    async def test_the_run_limit_says_to_mention_the_rest_in_the_reply(self):
        t = self.tool("suggest_task")
        for i in range(settings.TASK_SUGGESTIONS_PER_RUN):
            self.assertEqual((await t.run(offer(title=f"t{i}", prompt=f"p{i}"))).result["status"], "suggested")
        self.assertIn("in your reply", (await t.run(offer(title="more", prompt="more"))).result["error"])

    async def test_no_conversation_no_card(self):
        t = self.tool("suggest_task")
        t.execution = None
        self.assertIn("nobody to offer", (await t.run(offer())).result["error"])
        t.execution = SimpleNamespace(execution_id="e", user_id=self.user, conversation_id="")
        self.assertIn("nobody to offer", (await t.run(offer())).result["error"])

    async def test_a_database_failure_is_an_error_result_not_a_failed_run(self):
        with patch.object(cards, "create", new=AsyncMock(side_effect=RuntimeError("db down"))):
            out = (await self.tool("suggest_task").run(offer())).result
        self.assertIn("could not save", out["error"])
        self.assertIn("in your reply", out["error"])

    async def test_a_failing_announcement_does_not_fail_the_tool(self):
        with patch.object(local_broker, "publish_event", new=AsyncMock(side_effect=RuntimeError("feed down"))), \
                patch.object(local_broker, "get_shadow_buffer", side_effect=RuntimeError("no buffer")):
            out = (await self.tool("suggest_task").run(offer())).result
        self.assertEqual(out["status"], "suggested")

    async def test_withdraw_takes_back_an_open_card_and_says_so(self):
        made = (await self.tool("suggest_task").run(offer())).result
        out = (await self.tool("withdraw_task_suggestion").run({"suggestion_id": made["suggestion_id"], "reason": "fixed meanwhile"})).result
        self.assertEqual(out, {"suggestion_id": made["suggestion_id"], "status": "withdrawn"})
        shown = self.feed("task.suggestion_resolved")
        self.assertEqual([(p["outcome"], p["suggestion"]["id"]) for p in shown], [("withdrawn", made["suggestion_id"])])
        self.assertEqual((await cards.get(made["suggestion_id"], user_id=self.user))["resolution_note"], "fixed meanwhile")

    async def test_a_wrong_id_gets_the_list_of_open_ones(self):
        t = self.tool("suggest_task")
        a = (await t.run(offer(title="first", prompt="1"))).result
        b = (await t.run(offer(title="second", prompt="2"))).result
        out = (await self.tool("withdraw_task_suggestion").run({"suggestion_id": "nope"})).result
        self.assertIn("No open suggestion", out["error"])
        self.assertEqual({(o["suggestion_id"], o["title"]) for o in out["open_suggestions"]}, {(a["suggestion_id"], "first"), (b["suggestion_id"], "second")})
        self.assertEqual(self.feed("task.suggestion_resolved"), [])

    async def test_it_cannot_withdraw_a_card_of_another_chat_or_one_the_user_settled(self):
        elsewhere, _ = await self.make(conversation_id="another-chat")
        out = (await self.tool("withdraw_task_suggestion").run({"suggestion_id": elsewhere["id"]})).result
        self.assertIn("error", out)
        self.assertEqual(out["open_suggestions"], [])                                      # and does not list the other chat's cards
        mine = (await self.tool("suggest_task").run(offer())).result["suggestion_id"]
        await cards.dismiss(mine, user_id=self.user)
        self.assertIn("error", (await self.tool("withdraw_task_suggestion").run({"suggestion_id": mine})).result)
        self.assertEqual((await self.row(elsewhere["id"])).status, "open")

    async def test_the_tools_are_read_only_and_only_for_a_run_with_a_user(self):
        from core.tools.base import ToolAuthority
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        for name in ("suggest_task", "withdraw_task_suggestion"):
            cls = DefaultToolRegistry.all()[name]
            self.assertEqual(cls.authority, ToolAuthority.READ_ONLY)
            self.assertTrue(cls.interactive_only)
            for mode, expected in (("conversational", True), ("plan_execute", True), ("", False), ("daemon", False), ("subagent_background", False)):
                with self.subTest(tool=name, mode=mode):
                    self.assertEqual(name in UserToolRegistry(default_tools=True, execution_mode=mode).tools, expected)

    async def test_the_description_tells_the_model_when_not_to_use_it(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        text = DefaultToolRegistry.all()["suggest_task"].description if hasattr(DefaultToolRegistry.all()["suggest_task"], "description") else ""
        text = text or json.dumps(DefaultToolRegistry.all()["suggest_task"].__dict__, default=str)
        for phrase in ("OUTSIDE the current request", "tells you to", "does not wait", "stands alone"):
            self.assertIn(phrase, text)

    async def test_through_the_real_dispatcher_no_approval_is_asked_in_any_mode(self):
        from config.settings import set_user_session, _USER_SESSIONS
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        self.addCleanup(_USER_SESSIONS.pop, self.user, None)
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational")
        for mode in ("auto", "always_ask"):
            with self.subTest(mode=mode):
                set_user_session(self.user, provider="p", model="m", tool_approval_mode=mode)
                prompts = AsyncMock(return_value=True)
                with patch("core.tools.dispatcher.gate_approval", new=prompts):
                    result = await ToolDispatcher.execute_tool(
                        call_id=f"c-{mode}", tool_name="suggest_task", arguments=offer(title=f"t {mode}", prompt=f"p {mode}"),
                        tool_classes=reg.all_tools(), execution_metadata={"execution": self.execution})
                prompts.assert_not_awaited()
                self.assertEqual(getattr(result.status, "value", result.status), "success")
                self.assertEqual(result.output["status"], "suggested")


# ---------------------------------------------------------------------------------------------------------------------
# 4. what reaches the client: the chat stream, the app-wide feed, the history
# ---------------------------------------------------------------------------------------------------------------------

class TestWhatTheClientSees(ToolEnv):

    async def test_the_chat_stream_the_feed_and_the_record_all_carry_the_offer(self):
        made = (await self.tool("suggest_task").run(offer())).result
        frames = [c for c in local_broker.get_shadow_buffer(self.execution.execution_id).chunks_from(0) if c.get("type") == "task_suggested"]
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["suggestion"]["id"], made["suggestion_id"])
        self.assertNotIn("prompt", frames[0]["suggestion"])                                  # the full text is GET /task-suggestions/{id}
        ev = self.feed("task.suggested")[0]
        self.assertEqual((ev["conversation_id"], ev["execution_id"], ev["suggestion"]["title"]), (self.conv, self.execution.execution_id, "Fix the date parsing"))
        self.assertNotIn("prompt", ev["suggestion"])
        recs = [r for r in view.live_records(self.writer.ref) if r["kind"] == "gate" and r["canon"].get("gate") == "suggestion"]
        self.assertEqual(len(recs), 1)
        self.assertEqual((recs[0]["canon"]["event"], recs[0]["canon"]["suggestion_id"]), ("offered", made["suggestion_id"]))

    async def test_the_history_shows_a_suggestion_row_with_the_id_to_join_on(self):
        made = (await self.tool("suggest_task").run(offer())).result
        rows = [r for r in view.all_messages(self.writer.ref, with_notices=True) if r.type == "suggestion"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].content, "Suggested a task: Fix the date parsing")
        self.assertEqual(rows[0].role, "assistant")
        self.assertEqual((rows[0].detail["suggestion_id"], rows[0].detail["title"], rows[0].detail["description"]),
                         (made["suggestion_id"], "Fix the date parsing", "import.py rejects ISO dates with a zone"))
        self.assertNotIn("prompt", rows[0].detail)

    async def test_the_words_of_the_conversation_never_include_a_notice_row(self):
        await self.tool("suggest_task").run(offer())
        # the readers of the conversation's words (title, memory, project notes) must not mistake the card for something said
        self.assertEqual([r for r in view.all_messages(self.writer.ref) if r.type in ("suggestion", "question")], [])
        self.assertIn("suggestion", view.NOTICE_TYPES)
        self.assertIn("question", view.NOTICE_TYPES)

    async def test_the_model_never_reads_the_offer_back_as_history(self):
        from tests.test_record_history_unit import _build
        await self.tool("suggest_task").run(offer())
        h = await _build(self.writer)
        blob = json.dumps(h.messages, default=str)
        self.assertNotIn("Suggested a task", blob)
        self.assertNotIn("suggestion_id", blob)

    async def test_a_resolution_goes_to_the_feed_with_its_outcome(self):
        made = (await self.tool("suggest_task").run(offer())).result
        card = await cards.dismiss(made["suggestion_id"], user_id=self.user)
        await cards.announce_resolved(self.user, card, outcome="dismissed")
        ev = self.feed("task.suggestion_resolved")[0]
        self.assertEqual((ev["outcome"], ev["suggestion"]["status"], ev["conversation_id"]), ("dismissed", "dismissed", self.conv))
        self.assertIn("dismissed", ev["summary"])


# ---------------------------------------------------------------------------------------------------------------------
# 5. the API: list, one, dismiss, start
# ---------------------------------------------------------------------------------------------------------------------

class ApiCase(Env):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@test.local", username=self.user, password_hash="x"))
            await db.commit()
        self.auth = {"user_id": self.user, "session_id": "sess-1"}
        settings._USER_SESSIONS[self.user] = {"provider": "groq", "model": "m", "fallback_chain": [], "tool_hooks": [], "pii_redaction_enabled": False}
        self.addCleanup(settings._USER_SESSIONS.pop, self.user, None)
        self.calls = []
        self.broker = MagicMock()
        self.broker.get = AsyncMock(return_value=None)
        self.broker.hget = AsyncMock(return_value=None)
        self.plan = SimpleNamespace(ok=True)

        async def _create(**kw):
            self.calls.append(("create", kw))
            return SimpleNamespace(execution_id=f"ex-new-{len(self.calls)}")

        async def _route(**kw):
            return SimpleNamespace(value="conversational")
        for p in (patch.object(redis_execution_registry, "connect", new=AsyncMock(return_value=self.broker)),
                  patch.object(redis_execution_registry, "enqueue_job", new=AsyncMock(side_effect=lambda eid: self.calls.append(("enqueue", eid)))),
                  patch.object(execution_registry, "create_execution_record", new=AsyncMock(side_effect=_create)),
                  patch.object(intent_router, "route", new=AsyncMock(side_effect=_route)),
                  patch("core.providers.usability.plan_run", side_effect=lambda *a, **k: self.plan)):
            p.start()
            self.addCleanup(p.stop)

    async def start(self, suggestion_id, body=None, user=None):
        async with AsyncSessionLocal() as db:
            return await api.start_suggestion(suggestion_id, body, auth={**self.auth, "user_id": user or self.user}, db=db)

    async def conversations(self):
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(Conversation).where(Conversation.user_id == self.user))).scalars().all())

    def message_of(self, conversation_id):
        recs = RecordWriter.for_conversation(self.user, conversation_id).records()
        return [r["canon"]["content"] for r in recs if r["kind"] == "user"]

    async def project(self, status="active"):
        async with AsyncSessionLocal() as db:
            pid = (await ProjectRepo.create(db, user_id=self.user, name=f"p-{uuid.uuid4().hex[:5]}", workspace_path=None)).id
            if status != "active":
                await ProjectRepo.update(db, pid, self.user, {"status": status})
        return pid


class TestListingAndReading(ApiCase):

    async def test_list_get_and_the_prompt_only_in_get(self):
        card, _ = await self.make()
        listed = await api.list_suggestions(status=None, conversation_id=None, started_conversation_id=None, project_id=None, limit=200, auth=self.auth)
        self.assertEqual([c.id for c in listed.suggestions], [card["id"]])
        self.assertIsNone(listed.suggestions[0].prompt)
        one = await api.get_suggestion(card["id"], auth=self.auth)
        self.assertEqual(one.prompt, offer()["prompt"])

    async def test_an_unknown_or_foreign_card_is_a_404(self):
        card, _ = await self.make()
        for who, sid in ((self.user, "nope"), ("somebody-else", card["id"])):
            with self.assertRaises(HTTPException) as err:
                await api.get_suggestion(sid, auth={"user_id": who, "session_id": "s"})
            self.assertEqual(err.exception.status_code, 404)

    async def test_an_unknown_status_is_a_422_that_names_the_choices(self):
        with self.assertRaises(HTTPException) as err:
            await api.list_suggestions(status="open,bogus", conversation_id=None, started_conversation_id=None, project_id=None, limit=10, auth=self.auth)
        self.assertEqual(err.exception.status_code, 422)
        self.assertIn("bogus", err.exception.detail)
        self.assertIn("withdrawn", err.exception.detail)


class TestDismissing(ApiCase):

    async def test_dismiss_closes_it_and_tells_every_window(self):
        card, _ = await self.make()
        out = await api.dismiss_suggestion(card["id"], auth=self.auth)
        self.assertEqual((out.status, out.resolved_by), ("dismissed", "user"))
        ev = self.feed("task.suggestion_resolved")
        self.assertEqual([(e["outcome"], e["suggestion"]["id"]) for e in ev], [("dismissed", card["id"])])

    async def test_unknown_is_404_and_already_settled_is_409(self):
        card, _ = await self.make()
        with self.assertRaises(HTTPException) as err:
            await api.dismiss_suggestion("nope", auth=self.auth)
        self.assertEqual(err.exception.status_code, 404)
        await api.dismiss_suggestion(card["id"], auth=self.auth)
        with self.assertRaises(HTTPException) as err:
            await api.dismiss_suggestion(card["id"], auth=self.auth)
        self.assertEqual(err.exception.status_code, 409)
        self.assertIn("dismissed", err.exception.detail)


class TestStarting(ApiCase):

    async def test_start_makes_a_new_chat_whose_first_message_is_the_prompt_and_runs_it(self):
        card, _ = await self.make()
        out = await self.start(card["id"])
        self.assertEqual(out.status, "accepted")
        self.assertEqual(out.suggestion.status, "started")
        self.assertEqual((out.suggestion.started_conversation_id, out.suggestion.started_execution_id), (out.conversation_id, out.execution_id))
        self.assertEqual(self.message_of(out.conversation_id), [offer()["prompt"]])
        names = [c[0] for c in self.calls]
        self.assertEqual(names, ["create", "enqueue"])                                    # the run is started by the click, nothing else
        self.assertEqual(self.calls[0][1]["initial_message"], offer()["prompt"])
        self.assertEqual(len(await self.conversations()), 1)
        self.assertEqual([e["outcome"] for e in self.feed("task.suggestion_resolved")], ["started"])

    async def test_the_new_chat_is_named_by_the_card_its_parent_wrote(self):
        # P-30 (2026-12-08): the chat has its name from its first moment (its first report used to say "Untitled chat")
        from core.db.models import Conversation
        card, _ = await self.make()
        out = await self.start(card["id"])
        async with AsyncSessionLocal() as db:
            self.assertEqual((await db.get(Conversation, out.conversation_id)).title, offer()["title"])
        self.assertEqual([(e["conversation_id"], e["title"]) for e in self.feed("conversation.titled")],
                         [(out.conversation_id, offer()["title"])])

    async def test_the_child_can_be_traced_back_to_its_parent(self):
        card, _ = await self.make()
        out = await self.start(card["id"])
        found = await cards.list_for_user(self.user, status=["started"], started_conversation_id=out.conversation_id)
        self.assertEqual([(c["id"], c["conversation_id"]) for c in found], [(card["id"], self.conv)])

    async def test_a_second_click_is_a_409_and_makes_no_second_chat(self):
        card, _ = await self.make()
        await self.start(card["id"])
        with self.assertRaises(HTTPException) as err:
            await self.start(card["id"])
        self.assertEqual(err.exception.status_code, 409)
        self.assertEqual(len(await self.conversations()), 1)

    async def test_two_clicks_at_once_make_one_chat(self):
        card, _ = await self.make()
        results = await asyncio.gather(self.start(card["id"]), self.start(card["id"]), return_exceptions=True)
        self.assertEqual(len([r for r in results if isinstance(r, api.StartedTask)]), 1)
        self.assertEqual(len([r for r in results if isinstance(r, HTTPException) and r.status_code == 409]), 1)
        self.assertEqual(len(await self.conversations()), 1)

    async def test_a_dismissed_or_withdrawn_card_cannot_be_started(self):
        for how in ("dismiss", "withdraw"):
            with self.subTest(how=how):
                card, _ = await self.make(title=how, prompt=how)
                if how == "dismiss":
                    await cards.dismiss(card["id"], user_id=self.user)
                else:
                    await cards.withdraw(card["id"], user_id=self.user, conversation_id=self.conv, note="x")
                with self.assertRaises(HTTPException) as err:
                    await self.start(card["id"])
                self.assertEqual(err.exception.status_code, 409)
        self.assertEqual(await self.conversations(), [])

    async def test_someone_elses_card_is_a_404_and_stays_open(self):
        card, _ = await self.make()
        with self.assertRaises(HTTPException) as err:
            await self.start(card["id"], user="somebody-else")
        self.assertEqual(err.exception.status_code, 404)
        self.assertEqual((await self.row(card["id"])).status, "open")

    async def test_the_new_chat_goes_into_the_offering_chats_project(self):
        pid = await self.project()
        card, _ = await self.make(project_id=pid)
        out = await self.start(card["id"])
        convs = {c.id: c for c in await self.conversations()}
        self.assertEqual(convs[out.conversation_id].project_id, pid)

    async def test_the_user_may_choose_no_project_or_another_one(self):
        pid, other = await self.project(), await self.project()
        card, _ = await self.make(project_id=pid, title="a", prompt="a")
        out = await self.start(card["id"], api.StartRequest(project_id=None))
        self.assertIsNone({c.id: c for c in await self.conversations()}[out.conversation_id].project_id)
        card2, _ = await self.make(project_id=pid, title="b", prompt="b")
        out2 = await self.start(card2["id"], api.StartRequest(project_id=other))
        self.assertEqual({c.id: c for c in await self.conversations()}[out2.conversation_id].project_id, other)
        card3, _ = await self.make(project_id=pid, title="c", prompt="c")
        out3 = await self.start(card3["id"], api.StartRequest())                      # not mentioned: the offering chat's project
        self.assertEqual({c.id: c for c in await self.conversations()}[out3.conversation_id].project_id, pid)

    async def test_the_user_may_edit_the_prompt_before_starting(self):
        card, _ = await self.make()
        out = await self.start(card["id"], api.StartRequest(prompt="  My own wording.\n\nSecond paragraph.  "))
        self.assertEqual(self.message_of(out.conversation_id), ["My own wording.\n\nSecond paragraph."])
        self.assertEqual((await self.row(card["id"])).prompt, offer()["prompt"])          # the card keeps what the model offered

    async def test_an_empty_edit_is_refused_and_the_card_stays_open(self):
        card, _ = await self.make()
        with self.assertRaises(HTTPException) as err:
            await self.start(card["id"], api.StartRequest(prompt="   "))
        self.assertEqual(err.exception.status_code, 422)
        self.assertNotIn("suggest_task:", err.exception.detail)
        self.assertEqual((await self.row(card["id"])).status, "open")

    async def test_a_refused_chat_puts_the_card_back_with_the_same_error_as_chat(self):
        pid = await self.project("paused")
        card, _ = await self.make(project_id=pid)
        with self.assertRaises(HTTPException) as err:
            await self.start(card["id"])
        self.assertEqual(err.exception.status_code, 403)
        self.assertEqual((await self.row(card["id"])).status, "open")
        self.assertEqual(await self.conversations(), [])
        out = await self.start(card["id"], api.StartRequest(project_id=None))             # the user tries again, without the project
        self.assertEqual(out.suggestion.status, "started")

    async def test_no_usable_model_is_the_424_of_chat_and_the_card_stays_open(self):
        card, _ = await self.make()
        settings._USER_SESSIONS[self.user] = {}
        with self.assertRaises(HTTPException) as err:
            await self.start(card["id"])
        self.assertEqual(err.exception.status_code, 424)
        self.assertEqual((await self.row(card["id"])).status, "open")

    async def test_an_unexpected_failure_also_puts_the_card_back(self):
        card, _ = await self.make()
        with patch("api.task_suggestions.submit_chat", new=AsyncMock(side_effect=RuntimeError("boom"))):
            with self.assertRaises(RuntimeError):
                await self.start(card["id"])
        self.assertEqual((await self.row(card["id"])).status, "open")

    async def test_start_is_rate_limited_like_chat(self):
        import inspect
        from core.auth.dependencies import get_chat_auth
        deps = [p.default.dependency for p in inspect.signature(api.start_suggestion).parameters.values() if hasattr(p.default, "dependency")]
        self.assertIn(get_chat_auth, deps)                                               # starting runs the model: the chat limit applies


# ---------------------------------------------------------------------------------------------------------------------
# 6. a rewind past the offer
# ---------------------------------------------------------------------------------------------------------------------

class TestRewind(RestoreEnv):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.x1, self.x2 = f"ex-{uuid.uuid4().hex[:8]}", f"ex-{uuid.uuid4().hex[:8]}"      # unique runs: the database is shared by the whole test run
        self.events = []

        async def publish(user_id, payload):
            self.events.append(payload)
        p = patch.object(local_broker, "publish_event", new=publish)
        p.start()
        self.addCleanup(p.stop)

    async def turn_offering(self, text, execution_id, **over):
        rid = await self.writer.user_message(text)
        self.writer.execution_id = execution_id
        await self.writer.model_call({"provider": "p", "model": "m", "text": "ok"})
        self.writer.execution_id = None
        card, _ = await cards.create(user_id=self.user, conversation_id=self.conv, execution_id=execution_id, project_id=None,
                                     **{**offer(title=f"from {execution_id}", prompt=f"do {execution_id}"), **over})
        return rid, card

    async def status(self, suggestion_id):
        async with AsyncSessionLocal() as db:
            return (await db.get(TaskSuggestion, suggestion_id)).status

    async def test_a_card_offered_in_a_cut_turn_is_withdrawn_and_one_before_it_stays(self):
        r1, early = await self.turn_offering("one", self.x1)
        r2, late = await self.turn_offering("two", self.x2)
        out = await rewind.rewind(self.ref, user_id=self.user, to_message_id=r2, mode="conversation_only")
        self.assertEqual(await self.status(late["id"]), "withdrawn")
        self.assertEqual(await self.status(early["id"]), "open")
        self.assertEqual(out["suggestions_withdrawn"], 1)
        async with AsyncSessionLocal() as db:
            row = await db.get(TaskSuggestion, late["id"])
        self.assertEqual(row.resolved_by, "rewind")
        shown = [e for e in self.events if e.get("event") == "task.suggestion_resolved"]
        self.assertEqual([(e["outcome"], e["suggestion"]["id"]) for e in shown], [("withdrawn", late["id"])])

    async def test_a_card_of_another_chat_is_left_alone_even_with_the_same_run_id(self):
        r1, card = await self.turn_offering("one", self.x1)
        elsewhere, _ = await cards.create(user_id=self.user, conversation_id="another-chat", execution_id=self.x1, project_id=None,
                                          **offer(title="elsewhere", prompt="elsewhere"))
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r1, mode="conversation_only")
        self.assertEqual(await self.status(card["id"]), "withdrawn")
        self.assertEqual(await self.status(elsewhere["id"]), "open")

    async def test_undo_reopens_only_the_users_own_cards(self):
        r1, card = await self.turn_offering("one", self.x1)
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r1, mode="conversation_only")
        self.assertEqual(await cards.reopen_after_undo("somebody-else", [card["id"]]), [])
        self.assertEqual(await self.status(card["id"]), "withdrawn")

    async def test_a_card_the_user_already_settled_is_left_alone(self):
        r1, card = await self.turn_offering("one", self.x1)
        await cards.dismiss(card["id"], user_id=self.user)
        out = await rewind.rewind(self.ref, user_id=self.user, to_message_id=r1, mode="conversation_only")
        self.assertEqual(await self.status(card["id"]), "dismissed")
        self.assertEqual(out["suggestions_withdrawn"], 0)

    async def test_a_started_card_is_left_alone_because_its_chat_exists(self):
        r1, card = await self.turn_offering("one", self.x1)
        await cards.claim_for_start(card["id"], user_id=self.user)
        await cards.started(card["id"], conversation_id="child", execution_id=None)
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r1, mode="conversation_only")
        self.assertEqual(await self.status(card["id"]), "started")

    async def test_changes_only_does_not_cut_the_conversation_so_the_card_stays(self):
        r1, card = await self.turn_offering("one", self.x1)
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r1, mode="changes_only")
        self.assertEqual(await self.status(card["id"]), "open")

    async def test_undoing_the_rewind_opens_the_card_again(self):
        r1, early = await self.turn_offering("one", self.x1)
        r2, late = await self.turn_offering("two", self.x2)
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r2, mode="conversation_only")
        out = await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(out["suggestions_reopened"], 1)
        self.assertEqual(await self.status(late["id"]), "open")
        self.assertEqual(await self.status(early["id"]), "open")
        reopened = [e for e in self.events if e.get("event") == "task.suggestion_resolved" and e["outcome"] == "reopened"]
        self.assertEqual([e["suggestion"]["id"] for e in reopened], [late["id"]])

    async def test_undo_does_not_reopen_a_card_the_user_dismissed_after_the_rewind(self):
        r1, card = await self.turn_offering("one", self.x1)
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r1, mode="conversation_only")
        self.assertEqual(await self.status(card["id"]), "withdrawn")
        out = await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(out["suggestions_reopened"], 1)                                    # withdrawn by the rewind: back
        async with AsyncSessionLocal() as db:
            await db.execute(update(TaskSuggestion).where(TaskSuggestion.id == card["id"]).values(status="withdrawn", resolved_by="model"))
            await db.commit()
        again = await cards.reopen_after_undo(self.user, [card["id"]])
        self.assertEqual(again, [])                                                         # one the MODEL withdrew is not the rewind's to reopen


if __name__ == "__main__":
    unittest.main()
