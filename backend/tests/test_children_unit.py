"""
Removing a child once its work is done (P-29, decisions of 2026-12-07): core/children.py, core/execution/removal_gate.py, the two
tools, the answer endpoint, the running row, the history row, the user's own delete of a parent, per-process scratch and the read reach.

A child is a chat started from a task card (P-25). Cleanup, not undo: the chats, their scratch and processes, and what they set up for
their jobs go; what they produced stays. Tested on the real test database, the real record (rewind effects written by the real tools),
the real trash and a real wait through the broker.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core import children
from core import scratch
from core.broker import local_broker
from core.storage import trash
from tests.restore_support import RestoreEnv
from utils.workspace import get_user_root


# ---------------------------------------------------------------------------------------------------------------------
# helpers: real chats, linked by real cards
# ---------------------------------------------------------------------------------------------------------------------

async def new_user(prefix="pc"):
    from core.db.models import User
    from core.db.session import AsyncSessionLocal
    user = f"{prefix}{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add(User(id=user, email=f"{user}@t.local", username=user, password_hash="x"))
        await db.commit()
    return user


async def chat(user, title, project_id=None, conv_id=None):
    from core.db.models import Conversation
    from core.db.session import AsyncSessionLocal
    cid = conv_id or f"cv{uuid.uuid4().hex[:10]}"
    async with AsyncSessionLocal() as db:
        db.add(Conversation(id=cid, user_id=user, title=title, project_id=project_id))
        await db.commit()
    return cid


async def link(user, parent, child, project_id=None):
    """The parent offered a card; the user started it as ``child``."""
    from core import task_suggestions as cards
    card, _ = await cards.create(user_id=user, conversation_id=parent, execution_id=f"e{uuid.uuid4().hex[:8]}", project_id=project_id,
                                 title=f"job {uuid.uuid4().hex[:6]}", description="", prompt=f"do {uuid.uuid4().hex}")
    await cards.claim_for_start(card["id"], user_id=user)
    await cards.started(card["id"], conversation_id=child, execution_id=None)
    return card["id"]


async def row(cid):
    from core.db.models import Conversation
    from core.db.session import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        return await db.get(Conversation, cid)


def write(path: pathlib.Path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Family(unittest.IsolatedAsyncioTestCase):
    """parent -> a -> a1 ; parent -> b ; plus an unrelated chat."""

    async def asyncSetUp(self):
        self.user = await new_user()
        self.parent = await chat(self.user, "Plan the launch")
        self.a = await chat(self.user, "Research")
        self.a1 = await chat(self.user, "Deep dive")
        self.b = await chat(self.user, "Draft copy")
        self.other = await chat(self.user, "Unrelated")
        await link(self.user, self.parent, self.a)
        await link(self.user, self.a, self.a1)
        await link(self.user, self.parent, self.b)
        self.events = []

        async def publish(user_id, payload):
            if user_id == self.user:
                self.events.append(payload)
        p = patch.object(local_broker, "publish_event", new=publish)
        p.start()
        self.addCleanup(p.stop)

    def named(self, name):
        return [e for e in self.events if e.get("event") == name]


# ---------------------------------------------------------------------------------------------------------------------
# 1. the family
# ---------------------------------------------------------------------------------------------------------------------

class TestTheFamily(Family):

    async def test_children_and_theirs_with_depth_and_parent(self):
        nodes = await children.family(self.user, self.parent)
        self.assertEqual(set(nodes), {self.a, self.a1, self.b})
        self.assertEqual((nodes[self.a].depth, nodes[self.a1].depth, nodes[self.b].depth), (1, 2, 1))
        self.assertEqual((nodes[self.a1].parent_id, nodes[self.a1].parent_title), (self.a, "Research"))
        self.assertEqual(nodes[self.a].parent_title, "Plan the launch")
        self.assertEqual(nodes[self.a].children, [self.a1])
        self.assertGreater(nodes[self.a].last_activity, 0)

    async def test_a_middle_chat_sees_only_below_it_and_an_unrelated_one_nothing(self):
        self.assertEqual(set(await children.family(self.user, self.a)), {self.a1})
        self.assertEqual(await children.family(self.user, self.other), {})
        self.assertEqual(await children.family(self.user, self.a1), {})

    async def test_subtree_and_descendant(self):
        nodes = await children.family(self.user, self.parent)
        self.assertEqual(children.subtree(nodes, self.a), [self.a, self.a1])
        self.assertEqual(children.subtree(nodes, "nope"), [])
        self.assertTrue(await children.is_descendant(self.user, self.parent, self.a1))      # a grandparent reaches a grandchild
        self.assertFalse(await children.is_descendant(self.user, self.a, self.b))           # never a sibling
        self.assertFalse(await children.is_descendant(self.user, self.a1, self.parent))     # never upwards

    async def test_another_users_card_never_makes_a_child(self):
        stranger = await new_user()
        theirs = await chat(stranger, "theirs")
        await link(stranger, self.parent, theirs)                    # a card row of another user pointing at this chat's id
        self.assertNotIn(theirs, await children.family(self.user, self.parent))

    async def test_a_loop_in_the_links_does_not_hang(self):
        await link(self.user, self.a1, self.parent)                  # impossible in practice; the walk must still end
        nodes = await children.family(self.user, self.parent)
        self.assertEqual(set(nodes), {self.a, self.a1, self.b})


# ---------------------------------------------------------------------------------------------------------------------
# 2. the plan
# ---------------------------------------------------------------------------------------------------------------------

class TestThePlan(Family):

    async def test_a_child_brings_everything_below_it(self):
        write(get_user_root(self.user) / "conversations" / self.a1 / "notes.md", "12345")
        plan = await children.build_plan(self.user, self.parent, [self.a], "merged into the plan")
        self.assertEqual([c["id"] for c in plan["chats"]], [self.a, self.a1])
        a1 = plan["chats"][1]
        self.assertEqual((a1["depth"], a1["parent_id"], a1["parent_title"], a1["bytes"], a1["files"], a1["destination"], a1["skip"]),
                         (2, self.a, "Research", 5, 1, "trash", None))
        self.assertEqual(plan["reason"], "merged into the plan")
        self.assertEqual(plan["totals"], {"chats": 2, "bytes": 5, "to_trash": 2, "deleted": 0})
        self.assertEqual((plan["processes"], plan["set_up"], plan["library_files"]), ([], [], []))
        self.assertIn("trash_days", plan)

    async def test_only_descendants_can_be_named(self):
        for bad in (self.other, self.parent, "made-up"):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as err:
                await children.build_plan(self.user, self.parent, [bad])
            self.assertIn(bad, str(err.exception))
        with self.assertRaises(ValueError):
            await children.build_plan(self.user, self.a, [self.b])             # a sibling of the asker

    async def test_a_chat_with_a_run_going_is_left_with_everything_below_it(self):
        with patch.object(children, "chats_with_a_run_going", new=AsyncMock(return_value={self.a})):
            plan = await children.build_plan(self.user, self.parent, [self.a, self.b])
        skip = {c["id"]: c["skip"] for c in plan["chats"]}
        self.assertEqual(skip, {self.a: "running", self.a1: "running", self.b: None})
        self.assertEqual(plan["totals"]["chats"], 1)

    async def test_too_large_for_the_trash_says_deleted(self):
        write(get_user_root(self.user) / "conversations" / self.b / "big.bin", "x" * 100)
        with patch("core.storage.expiry._trash_limits", return_value=(50, 10_000)):
            plan = await children.build_plan(self.user, self.parent, [self.b])
        self.assertEqual(plan["chats"][0]["destination"], "deleted")
        self.assertEqual((plan["totals"]["to_trash"], plan["totals"]["deleted"]), (0, 1))

    async def test_the_trash_room_is_shared_by_the_chats_of_one_plan(self):
        for cid in (self.a, self.b):
            write(get_user_root(self.user) / "conversations" / cid / "f.bin", "x" * 60)
        with patch("core.storage.expiry._trash_limits", return_value=(1000, 100)):
            plan = await children.build_plan(self.user, self.parent, [self.a, self.b])
        self.assertEqual(sorted(c["destination"] for c in plan["chats"]), ["deleted", "trash", "trash"])  # a1 is empty: 0 bytes

    async def test_running_processes_of_the_chats_are_listed(self):
        from core.db.repository import ProcessRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await ProcessRepo.create(db, user_id=self.user, command=["npm", "run", "dev"], cwd=".", log_path="x.log", pid=1,
                                     conversation_id=self.a1)
            await ProcessRepo.create(db, user_id=self.user, command=["other"], cwd=".", log_path="y.log", pid=2,
                                     conversation_id=self.other)
        plan = await children.build_plan(self.user, self.parent, [self.a])
        self.assertEqual([(p["command"], p["chat_id"], p["chat_title"]) for p in plan["processes"]], [("npm run dev", self.a1, "Deep dive")])


# ---------------------------------------------------------------------------------------------------------------------
# 3. applying the answer
# ---------------------------------------------------------------------------------------------------------------------

class TestApplying(Family):

    async def test_the_chats_go_to_the_trash_deepest_first_and_everyone_is_told(self):
        write(get_user_root(self.user) / "conversations" / self.a1 / "notes.md", "n")
        plan = await children.build_plan(self.user, self.parent, [self.a])
        order = []
        real = children._remove_chat

        async def spy(user_id, node, used):
            order.append(node.id)
            return await real(user_id, node, used)
        with patch.object(children, "_remove_chat", new=spy):
            out = await children.apply(self.user, self.parent, plan)
        self.assertEqual(order, [self.a1, self.a])
        self.assertEqual({c["id"]: c["outcome"] for c in out["chats"]}, {self.a: "trashed", self.a1: "trashed"})
        self.assertIsNone(await row(self.a))
        self.assertIsNone(await row(self.a1))
        self.assertIsNotNone(await row(self.b))                          # not named: stays
        self.assertFalse((get_user_root(self.user) / "conversations" / self.a1).exists())
        entries = [e for e in trash.list_entries(self.user) if e.kind == "conversation"]
        self.assertEqual(len(entries), 2)
        self.assertEqual({e.extra["reason"] for e in entries}, {"removed by its parent"})
        logged = [l for l in trash.read_log(self.user) if l.get("kind") == "conversation" and l.get("action") == "trashed"]
        self.assertEqual(sorted(l["files"] for l in logged), [0, 1])              # the log counts the files, as a restore does
        [removed] = self.named("conversations.removed")
        self.assertEqual(set(removed["conversation_ids"]), {self.a, self.a1})
        self.assertTrue(removed["summary"])

    async def test_a_kept_chat_keeps_everything_below_it(self):
        plan = await children.build_plan(self.user, self.parent, [self.a, self.b])
        out = await children.apply(self.user, self.parent, plan, keep_chats=[self.a])
        outcome = {c["id"]: c["outcome"] for c in out["chats"]}
        self.assertEqual(outcome, {self.a: "kept", self.a1: "kept", self.b: "trashed"})
        self.assertIsNotNone(await row(self.a1))

    async def test_an_id_not_in_the_plan_is_refused_before_anything_happens(self):
        plan = await children.build_plan(self.user, self.parent, [self.b])
        for kw in (dict(keep_chats=[self.a]), dict(remove_set_up=["daemon:x"]), dict(delete_attachment_ids=["f1"])):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                await children.apply(self.user, self.parent, plan, **kw)
        self.assertIsNotNone(await row(self.b))

    async def test_a_chat_that_started_running_since_the_card_is_left(self):
        plan = await children.build_plan(self.user, self.parent, [self.a, self.b])
        with patch.object(children, "chats_with_a_run_going", new=AsyncMock(return_value={self.a})):
            out = await children.apply(self.user, self.parent, plan)
        outcome = {c["id"]: (c["outcome"], c["why"]) for c in out["chats"]}
        self.assertEqual(outcome[self.a], ("skipped", "a run is going there"))
        self.assertEqual(outcome[self.a1], ("skipped", "a run is going there"))
        self.assertEqual(outcome[self.b][0], "trashed")

    async def test_a_chat_gone_meanwhile_is_skipped_not_an_error(self):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        plan = await children.build_plan(self.user, self.parent, [self.b])
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, self.b)
        out = await children.apply(self.user, self.parent, plan)
        self.assertEqual(out["chats"][0]["outcome"], "skipped")
        self.assertEqual(self.named("conversations.removed"), [])

    async def test_too_large_is_deleted_outright(self):
        write(get_user_root(self.user) / "conversations" / self.b / "big.bin", "x" * 100)
        with patch("core.storage.expiry._trash_limits", return_value=(50, 10_000)):
            plan = await children.build_plan(self.user, self.parent, [self.b])
            out = await children.apply(self.user, self.parent, plan)
        self.assertEqual((out["chats"][0]["outcome"], out["chats"][0]["why"]), ("deleted", "too large for the trash"))
        self.assertFalse((get_user_root(self.user) / "conversations" / self.b).exists())
        self.assertEqual([e for e in trash.list_entries(self.user) if e.kind == "conversation"], [])

    async def test_if_the_rows_cannot_go_the_files_are_put_back(self):
        folder = get_user_root(self.user) / "conversations" / self.b
        write(folder / "keep.md", "k")
        plan = await children.build_plan(self.user, self.parent, [self.b])
        with patch("core.db.repository.DBRepo.delete_conversation_and_children", new=AsyncMock(side_effect=RuntimeError("db"))):
            out = await children.apply(self.user, self.parent, plan)
        self.assertEqual(out["chats"][0]["outcome"], "skipped")
        self.assertTrue((folder / "keep.md").exists())
        self.assertIsNotNone(await row(self.b))

    async def test_its_running_processes_are_stopped_first(self):
        from core.db.repository import ProcessRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            p = await ProcessRepo.create(db, user_id=self.user, command=["srv"], cwd=".", log_path="x.log", pid=1, conversation_id=self.b)
        plan = await children.build_plan(self.user, self.parent, [self.b])
        stop = AsyncMock(return_value={"status": "stopped"})
        with patch("core.shell.executor.ShellExecutor.stop_background", new=stop):
            out = await children.apply(self.user, self.parent, plan)
        stop.assert_awaited_once_with(p.id, self.user)
        self.assertEqual(out["processes"], [{"id": p.id, "outcome": "stopped"}])

    async def test_library_files_only_these_chats_use_go_when_chosen(self):
        from core.db.models import Attachment, ConversationAttachment
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            only = Attachment(id=f"at{uuid.uuid4().hex[:8]}", user_id=self.user, attachment_type="file", filename="only.csv")
            shared = Attachment(id=f"at{uuid.uuid4().hex[:8]}", user_id=self.user, attachment_type="file", filename="shared.csv")
            db.add_all([only, shared])
            db.add(ConversationAttachment(conversation_id=self.b, user_id=self.user, attachment_type="file", attachment_id=only.id))
            db.add(ConversationAttachment(conversation_id=self.b, user_id=self.user, attachment_type="file", attachment_id=shared.id))
            db.add(ConversationAttachment(conversation_id=self.other, user_id=self.user, attachment_type="file", attachment_id=shared.id))
            await db.commit()
            only_id, shared_id = only.id, shared.id
        plan = await children.build_plan(self.user, self.parent, [self.b])
        self.assertEqual({f["attachment_id"]: f["removable"] for f in plan["library_files"]}, {only_id: True, shared_id: False})
        out = await children.apply(self.user, self.parent, plan, delete_attachment_ids=[only_id, shared_id])
        self.assertEqual(out["library_files"]["deleted"], 1)
        async with AsyncSessionLocal() as db:
            self.assertIsNone(await db.get(Attachment, only_id))
            self.assertIsNotNone(await db.get(Attachment, shared_id))     # another chat still uses it


class TestRestoreBringsAChildBackAsAChild(Family):

    async def test_restoring_brings_the_row_and_its_own_cards_back(self):
        from core.storage import cleaner_run
        write(get_user_root(self.user) / "conversations" / self.a / "work.md", "w")
        plan = await children.build_plan(self.user, self.parent, [self.a])
        await children.apply(self.user, self.parent, plan)
        self.assertEqual(set(await children.family(self.user, self.parent)), {self.b})
        by_id = {e.extra["conversation"]["id"]: e for e in trash.list_entries(self.user) if e.kind == "conversation"}
        self.assertEqual(len(by_id[self.a].extra["task_cards"]), 1)       # the card that started a1 went with a
        from core.record import layout
        from core.storage.cleaner import Roots
        from utils import workspace
        roots = Roots(pathlib.Path(workspace.WORKSPACE_ROOT), layout.root(), None, None)     # the test's own folders
        await cleaner_run.restore_item(self.user, by_id[self.a].id, roots)
        await cleaner_run.restore_item(self.user, by_id[self.a1].id, roots)
        self.assertEqual((await row(self.a)).title, "Research")
        self.assertTrue((get_user_root(self.user) / "conversations" / self.a / "work.md").exists())
        nodes = await children.family(self.user, self.parent)
        self.assertEqual(set(nodes), {self.a, self.a1, self.b})            # a is a child again, and a1 its child again
        self.assertEqual(nodes[self.a1].parent_id, self.a)

    async def test_a_card_of_someone_else_in_the_snapshot_is_not_put_back(self):
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            out = await children.cards_from_snapshot(db, self.user, [{"id": "x1", "user_id": "intruder", "conversation_id": self.a,
                                                                       "title": "t", "prompt": "p"}, "junk", {"user_id": self.user}])
        self.assertEqual(out, [])


# ---------------------------------------------------------------------------------------------------------------------
# 4. what the children set up, from the real rewind records
# ---------------------------------------------------------------------------------------------------------------------

class SetUpEnv(RestoreEnv):
    """self.conv is the child (its records are written by the real tools); a parent chat offered its card."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from core.db.models import User
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@t.local", username=self.user, password_hash="x"))
            await db.commit()
        self.parent = await chat(self.user, "Parent")
        await chat(self.user, "Child", conv_id=self.conv)
        await link(self.user, self.parent, self.conv)

    async def node(self):
        return (await children.family(self.user, self.parent))[self.conv]

    async def items(self):
        n = await self.node()
        found = await asyncio.to_thread(children.collect_set_up, self.user, [n])
        return {i.id: i for i in await children.assess(self.user, found, {n.id: n.last_activity})}

    async def daemon(self, name):
        from core.daemons.registry import daemon_registry
        return await daemon_registry.get(self.user, name)


class TestWhatTheyCreatedAndChanged(SetUpEnv):

    async def test_the_record_says_what_was_set(self):
        await self.turn()
        await self.call("create_daemon_config", {"name": "watcher", "trigger_message": "check", "run_interval_seconds": 120})
        [effect] = [e for e in self.effects() if e.get("kind") == "entity"]
        self.assertEqual(effect["entity"]["set"]["trigger_message"], "check")
        self.assertEqual(effect["entity"]["set"]["run_interval_seconds"], 120)

    async def test_a_created_daemon_is_offered_for_deletion_ticked(self):
        await self.turn()
        await self.call("create_daemon_config", {"name": "watcher", "trigger_message": "check"})
        item = (await self.items())["daemon:watcher"]
        self.assertEqual((item.action, item.chat_id, item.flag), ("delete", self.conv, None))
        plan = await children.build_plan(self.user, self.parent, [self.conv])
        [shown] = plan["set_up"]
        self.assertEqual((shown["id"], shown["action"], shown["default"], shown["flag"], shown["detail"]),
                         ("daemon:watcher", "delete", True, None, "Created by Child"))
        out = await children.apply(self.user, self.parent, plan, remove_set_up=["daemon:watcher"])
        self.assertEqual(out["set_up"][0]["outcome"], "deleted")
        self.assertIsNone(await self.daemon("watcher"))

    async def test_an_edit_puts_back_only_the_fields_the_child_set(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d1", "description": "old", "max_steps": 3, "system_prompt": "orig"})
        await self.turn()
        await self.call("edit_daemon_config", {"name": "d1", "description": "new"})
        item = (await self.items())["daemon:d1"]
        self.assertEqual((item.action, set(item.set_fields)), ("restore", {"description"}))
        plan = await children.build_plan(self.user, self.parent, [self.conv])
        self.assertIn("description", plan["set_up"][0]["detail"])
        await daemon_registry.upsert(self.user, {"name": "d1", "max_steps": 7})            # the user's own later change elsewhere
        await children.apply(self.user, self.parent, plan, remove_set_up=["daemon:d1"])
        row = await self.daemon("d1")
        self.assertEqual((row.description, row.max_steps, row.system_prompt), ("old", 7, "orig"))

    async def test_a_schedule_is_put_back_whole(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d2", "run_interval_seconds": 3600})
        await self.turn()
        await self.call("edit_daemon_config", {"name": "d2", "schedule_cron": "0 9 * * *"})
        plan = await children.build_plan(self.user, self.parent, [self.conv])
        await children.apply(self.user, self.parent, plan, remove_set_up=["daemon:d2"])
        row = await self.daemon("d2")
        self.assertEqual((row.run_interval_seconds, row.schedule_cron), (3600, None))

    async def test_a_schedule_is_put_back_whole_even_when_the_record_names_one_field(self):
        # the record says only the cron changed (as a hand-written or other tool's record might); the interval is put back with it
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d8", "schedule_cron": "0 9 * * *"})       # the child moved it to a clock time
        rec = [{"ts": datetime.now(timezone.utc).isoformat(), "canon": {"kind": "entity", "entity": {
            "type": "daemon", "name": "d8", "mode": "edit", "before": {"run_interval_seconds": 3600, "schedule_cron": None,
                                                                         "schedule_timezone": None},
            "set": {"schedule_cron": "0 9 * * *"}}}}]
        with patch.object(children, "_effects_of", return_value=rec):
            plan = await children.build_plan(self.user, self.parent, [self.conv])
            self.assertEqual(plan["set_up"][0]["flag"], None)
            await children.apply(self.user, self.parent, plan, remove_set_up=["daemon:d8"])
        row = await self.daemon("d8")
        self.assertEqual((row.run_interval_seconds, row.schedule_cron), (3600, None))

    async def test_changed_since_is_flagged_unticked_and_never_overwritten_unless_ticked(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d3", "description": "old"})
        await self.turn()
        await self.call("edit_daemon_config", {"name": "d3", "description": "child's"})
        await daemon_registry.upsert(self.user, {"name": "d3", "description": "the user's"})
        plan = await children.build_plan(self.user, self.parent, [self.conv])
        [shown] = plan["set_up"]
        self.assertEqual((shown["flag"], shown["default"]), ("changed_since", False))
        out = await children.apply(self.user, self.parent, plan)                            # left unticked
        self.assertEqual(out["set_up"][0]["outcome"], "kept")
        self.assertEqual((await self.daemon("d3")).description, "the user's")

    async def test_a_change_after_the_card_was_shown_is_not_overwritten(self):
        from core.daemons.registry import daemon_registry
        await self.turn()
        await self.call("create_daemon_config", {"name": "d4", "trigger_message": "go"})
        plan = await children.build_plan(self.user, self.parent, [self.conv])
        await daemon_registry.upsert(self.user, {"name": "d4", "trigger_message": "changed meanwhile"})
        out = await children.apply(self.user, self.parent, plan, remove_set_up=["daemon:d4"])
        self.assertEqual(out["set_up"][0]["outcome"], "skipped")
        self.assertIn("changed after you saw the card", out["set_up"][0]["why"])
        self.assertIsNotNone(await self.daemon("d4"))

    async def test_in_use_is_flagged_when_it_ran_after_the_childs_last_message(self):
        from core.db.models import ExecutionMetrics
        from core.db.session import AsyncSessionLocal
        await self.turn()
        await self.call("create_daemon_config", {"name": "d5", "trigger_message": "go"})
        async with AsyncSessionLocal() as db:
            db.add(ExecutionMetrics(execution_id=str(uuid.uuid4()), conversation_id=self.parent, user_id=self.user, status="completed",
                                    daemon_name="d5", created_at=datetime.now(timezone.utc) + timedelta(minutes=5)))
            await db.commit()
        item = (await self.items())["daemon:d5"]
        self.assertEqual(item.flag, "in_use")
        self.assertIn("ran 1 time", item.flag_note)

    async def test_older_records_that_do_not_say_what_was_set_are_unknown(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d6"})
        old = [{"ts": datetime.now(timezone.utc).isoformat(),
                "canon": {"kind": "entity", "entity": {"type": "daemon", "name": "d6", "mode": "create"}}}]
        with patch.object(children, "_effects_of", return_value=old):
            item = (await self.items())["daemon:d6"]
        self.assertEqual(item.flag, "unknown")

    async def test_created_and_then_deleted_by_the_children_is_not_listed(self):
        await self.turn()
        await self.call("create_daemon_config", {"name": "d7", "trigger_message": "go"})
        await self.call("delete_daemon_config", {"name": "d7"})
        self.assertNotIn("daemon:d7", await self.items())

    async def test_an_agent_definition_is_found_too(self):
        await self.turn()
        await self.call("create_subagent_config", {"name": "scout", "description": "finds things", "system_prompt": "look"})
        self.assertEqual((await self.items())["agent:scout"].action, "delete")


# ---------------------------------------------------------------------------------------------------------------------
# 5. the card: a real wait through the broker
# ---------------------------------------------------------------------------------------------------------------------

class Wait(Family):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from core.record import context as record_context
        from core.record.recorder import RecordWriter
        p = patch("config.settings.APPROVAL_CANCEL_POLL_SECONDS", 0.05)
        p.start()
        self.addCleanup(p.stop)
        self.writer = RecordWriter.for_conversation(self.user, self.parent)
        await self.writer.user_message("go")
        token = record_context.set_current(self.writer)
        self.addCleanup(record_context.reset, token)

    async def registered(self):
        from core.execution import execution_registry
        from core.execution.models import ExecutionStatus
        from core.execution.redis_registry import redis_execution_registry
        ex = await execution_registry.create_execution_record(conversation_id=self.parent, user_id=self.user, session_id="",
                                                              execution_mode="conversational", execution_id=str(uuid.uuid4()))
        ex.status = ExecutionStatus.RUNNING
        await redis_execution_registry.mark_execution_running(ex.execution_id)
        return ex

    async def until(self, name, task=None):
        for _ in range(400):
            if self.named(name):
                return self.named(name)[-1]
            if task is not None and task.done():
                task.result()
            await asyncio.sleep(0.02)
        self.fail(f"{name} was not published; got {[e['event'] for e in self.events]}")

    def ask(self, ex, plan, **kw):
        from core.execution import removal_gate
        return asyncio.create_task(removal_gate.gate_removal(ex, plan, call_id="call-1", **kw))

    def chunks(self, ex):
        return [c for c in local_broker.get_shadow_buffer(ex.execution_id).chunks_from(0) if str(c.get("type", "")).startswith("removal")]

    def rows(self):
        from core.record import view
        from core.record.backend import StreamRef
        return [r for r in view.all_messages(StreamRef.conversation(self.user, self.parent), with_notices=True) if r.type == "removal"]


class TestTheCard(Wait):

    async def test_approved_it_removes_and_everyone_hears(self):
        from core.execution import removal_gate
        from core.execution.models import ExecutionStatus
        ex = await self.registered()
        plan = await children.build_plan(self.user, self.parent, [self.a, self.b], "done with both")
        task = self.ask(ex, plan)
        asked = await self.until("execution.awaiting_removal", task)
        self.assertEqual((asked["conversation_id"], asked["plan"]["totals"]["chats"]), (self.parent, 3))
        self.assertEqual(ex.status, ExecutionStatus.AWAITING_INPUT)
        [required] = self.chunks(ex)
        self.assertEqual((required["type"], required["removal_token"], required["call_id"]), ("removal_required", asked["removal_token"], "call-1"))
        self.assertTrue(await removal_gate.resolve_removal(ex.execution_id, asked["removal_token"], approve=True, keep_chats=[self.b]))
        got = await asyncio.wait_for(task, 10)
        self.assertEqual(got["outcome"], "removed")
        self.assertEqual({c["id"]: c["outcome"] for c in got["results"]["chats"]}, {self.a: "trashed", self.a1: "trashed", self.b: "kept"})
        self.assertEqual(ex.status, ExecutionStatus.RUNNING)
        self.assertEqual([c["type"] for c in self.chunks(ex)], ["removal_required", "removal_resolved"])
        self.assertEqual((await self.until("execution.removal_resolved"))["outcome"], "removed")
        [r] = self.rows()
        self.assertEqual((r.content, r.detail["outcome"], r.tool_call_id), ("Removed 2 chats", "removed", "call-1"))

    async def test_declined_removes_nothing_and_the_run_goes_on(self):
        from core.execution import removal_gate
        ex = await self.registered()
        plan = await children.build_plan(self.user, self.parent, [self.b])
        task = self.ask(ex, plan)
        asked = await self.until("execution.awaiting_removal", task)
        self.assertTrue(await removal_gate.resolve_removal(ex.execution_id, asked["removal_token"], approve=False))
        got = await asyncio.wait_for(task, 5)
        self.assertEqual((got["outcome"], got["results"]), ("declined", None))
        self.assertIsNotNone(await row(self.b))
        self.assertFalse(ex.cancel_token.cancelled)
        self.assertEqual(self.rows()[0].content, "Asked to remove 1 chat (declined)")

    async def test_no_answer_removes_nothing(self):
        ex = await self.registered()
        plan = await children.build_plan(self.user, self.parent, [self.b])
        got = await asyncio.wait_for(self.ask(ex, plan, timeout_seconds=1), 10)
        self.assertEqual(got["outcome"], "timed_out")
        self.assertIsNotNone(await row(self.b))

    async def test_stop_ends_the_wait(self):
        from core.execution.redis_registry import redis_execution_registry
        ex = await self.registered()
        plan = await children.build_plan(self.user, self.parent, [self.b])
        task = self.ask(ex, plan)
        await self.until("execution.awaiting_removal", task)
        await redis_execution_registry.mark_execution_cancelled(ex.execution_id, reason="user")
        got = await asyncio.wait_for(task, 5)
        self.assertEqual(got["outcome"], "cancelled")
        self.assertTrue(ex.cancel_token.cancelled)
        self.assertIsNotNone(await row(self.b))

    async def test_an_answer_that_does_not_fit_the_plan_is_refused_and_the_card_stays(self):
        from core.execution import removal_gate
        ex = await self.registered()
        plan = await children.build_plan(self.user, self.parent, [self.b])
        task = self.ask(ex, plan, timeout_seconds=30)
        asked = await self.until("execution.awaiting_removal", task)
        with self.assertRaises(removal_gate.RemovalError):
            await removal_gate.resolve_removal(ex.execution_id, asked["removal_token"], approve=True, keep_chats=[self.other])
        self.assertFalse(task.done())
        self.assertFalse(await removal_gate.resolve_removal(ex.execution_id, "wrong-token", approve=False))
        self.assertTrue(await removal_gate.resolve_removal(ex.execution_id, asked["removal_token"], approve=False))
        self.assertFalse(await removal_gate.resolve_removal(ex.execution_id, asked["removal_token"], approve=False))   # answered
        await asyncio.wait_for(task, 5)

    async def test_a_failed_removal_is_told_to_the_model_not_raised(self):
        from core.execution import removal_gate
        ex = await self.registered()
        plan = await children.build_plan(self.user, self.parent, [self.b])
        task = self.ask(ex, plan)
        asked = await self.until("execution.awaiting_removal", task)
        with patch.object(children, "apply", new=AsyncMock(side_effect=RuntimeError("boom"))):
            await removal_gate.resolve_removal(ex.execution_id, asked["removal_token"], approve=True)
            got = await asyncio.wait_for(task, 5)
        self.assertEqual(got["outcome"], "declined")
        self.assertIn("could not be done", got["results"]["error"])

    async def test_the_running_list_and_the_endpoint(self):
        from fastapi import HTTPException
        from api.approval import RemovalAnswerRequest, answer_removal
        from api.executions import _open_removal, list_running_executions
        ex = await self.registered()
        plan = await children.build_plan(self.user, self.parent, [self.b])
        self.assertEqual(await _open_removal(ex, self.user), {})
        task = self.ask(ex, plan, timeout_seconds=30)
        asked = await self.until("execution.awaiting_removal", task)
        fields = await _open_removal(ex, self.user)
        self.assertEqual((fields["removal_token"], fields["removal_plan"]["totals"]), (asked["removal_token"], plan["totals"]))
        self.assertEqual(await _open_removal(ex, "someone-else"), {})
        [r] = [x for x in await list_running_executions(auth={"user_id": self.user}) if x.execution_id == ex.execution_id]
        self.assertEqual((r.status, r.removal_token), ("awaiting_input", asked["removal_token"]))
        with self.assertRaises(HTTPException) as err:
            await answer_removal(ex.execution_id, RemovalAnswerRequest(removal_token=asked["removal_token"], approve=True),
                                 auth={"user_id": "a-different-user"})
        self.assertEqual(err.exception.status_code, 403)
        with self.assertRaises(HTTPException) as err:
            await answer_removal(ex.execution_id, RemovalAnswerRequest(removal_token=asked["removal_token"], approve=True,
                                                                       remove_set_up=["daemon:nope"]), auth={"user_id": self.user})
        self.assertEqual(err.exception.status_code, 422)
        with self.assertRaises(HTTPException) as err:
            await answer_removal(ex.execution_id, RemovalAnswerRequest(removal_token="nope", approve=True), auth={"user_id": self.user})
        self.assertEqual(err.exception.status_code, 404)
        out = await answer_removal(ex.execution_id, RemovalAnswerRequest(removal_token=asked["removal_token"], approve=False),
                                   auth={"user_id": self.user})
        self.assertEqual(out["status"], "declined")
        await asyncio.wait_for(task, 5)
        self.assertEqual(await _open_removal(ex, self.user), {})


class TestCheckAnswer(unittest.TestCase):

    def test_ids_are_checked_against_the_plan_and_repeats_dropped(self):
        from core.execution.removal_gate import RemovalError, check_answer
        plan = {"chats": [{"id": "c1"}], "set_up": [{"id": "daemon:x"}], "library_files": [{"attachment_id": "f1"}]}
        self.assertEqual(check_answer(plan, True, ["daemon:x", "daemon:x"], ["c1"], ["f1"]),
                         {"approve": True, "remove_set_up": ["daemon:x"], "keep_chats": ["c1"], "delete_attachment_ids": ["f1"]})
        self.assertEqual(check_answer(plan, False, ["junk"], None, None)["remove_set_up"], [])     # a decline carries nothing
        for args in ((["daemon:y"], None, None), (None, ["c2"], None), (None, None, ["f2"])):
            with self.subTest(args=args), self.assertRaises(RemovalError):
                check_answer(plan, True, *args)


# ---------------------------------------------------------------------------------------------------------------------
# 6. the tools
# ---------------------------------------------------------------------------------------------------------------------

class TestTheTools(Wait):

    def tool(self, name, ex):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        t = DefaultToolRegistry.all()[name]()
        t.execution, t.call_id = ex, "call-7"
        return t

    async def test_both_are_for_runs_with_a_user_only(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        for name in ("list_children", "remove_children"):
            self.assertTrue(DefaultToolRegistry.all()[name].interactive_only, name)

    async def test_list_children(self):
        ex = await self.registered()
        out = (await self.tool("list_children", ex).run({})).result
        rows = {c["conversation_id"]: c for c in out["children"]}
        self.assertEqual(set(rows), {self.a, self.a1, self.b})
        self.assertEqual((rows[self.a1]["parent"], rows[self.a1]["depth"], rows[self.a1]["running"]), ("Research", 2, False))
        lonely = SimpleNamespace(user_id=self.user, conversation_id=self.other)
        self.assertEqual((await self.tool("list_children", lonely).run({})).result["children"], [])

    async def test_remove_children_refusals_say_what_to_do(self):
        ex = await self.registered()
        t = self.tool("remove_children", ex)
        self.assertIn("at least one", (await t.run({"conversation_ids": [" "], "reason": "x"})).result["error"])
        self.assertIn("list_children", (await t.run({"conversation_ids": [self.other], "reason": "x"})).result["error"])
        with patch.object(children, "chats_with_a_run_going", new=AsyncMock(return_value={self.b})):
            self.assertIn("run is going", (await t.run({"conversation_ids": [self.b], "reason": "x"})).result["error"])
        none = self.tool("remove_children", SimpleNamespace(user_id=self.user, conversation_id=None))
        self.assertIn("nobody to ask", (await none.run({"conversation_ids": [self.b], "reason": "x"})).result["error"])

    async def test_remove_children_waits_for_the_card_and_tells_the_model(self):
        from core.execution import removal_gate
        ex = await self.registered()
        task = asyncio.create_task(self.tool("remove_children", ex).run({"conversation_ids": [self.b], "reason": "merged"}))
        asked = await self.until("execution.awaiting_removal", task)
        self.assertEqual(asked["plan"]["reason"], "merged")
        await removal_gate.resolve_removal(ex.execution_id, asked["removal_token"], approve=True)
        out = (await asyncio.wait_for(task, 10)).result
        self.assertEqual((out["outcome"], out["summary"]), ("removed", "Removed 1 chat"))
        self.assertIn("Tell the user", out["note"])

    def test_what_the_model_is_told_for_each_outcome(self):
        from tools.default.children_tools import for_the_model
        plan = {"totals": {"chats": 2}}
        self.assertIn("Do not ask again", for_the_model(plan, {"outcome": "declined"})["note"])
        self.assertIn("ask again later", for_the_model(plan, {"outcome": "timed_out"})["note"])
        self.assertIn("stopped", for_the_model(plan, {"outcome": "cancelled"})["note"])


# ---------------------------------------------------------------------------------------------------------------------
# 7. the user's own delete of a parent
# ---------------------------------------------------------------------------------------------------------------------

class TestDeletingAParent(Family):

    async def preview(self, cid):
        from api.conversation_management import delete_conversation_preview
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return await delete_conversation_preview(cid, auth={"user_id": self.user}, db=db)

    async def delete(self, cid, **body):
        from api.conversation_management import delete_conversation
        from api.schemas.requests import DeleteConversationRequest
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return await delete_conversation(cid, DeleteConversationRequest(**body) if body else None, auth={"user_id": self.user}, db=db)

    async def test_the_preview_offers_the_children_and_a_chat_without_any_says_none(self):
        out = await self.preview(self.parent)
        self.assertEqual({c["id"] for c in out.children["chats"]}, {self.a, self.a1, self.b})
        self.assertIsNone((await self.preview(self.other)).children)

    async def test_without_asking_the_children_stay(self):
        out = await self.delete(self.parent)
        self.assertIsNone(out["children"])
        self.assertIsNone(await row(self.parent))
        self.assertIsNotNone(await row(self.a))

    async def test_with_remove_children_they_go_to_the_trash_and_the_parent_is_deleted(self):
        out = await self.delete(self.parent, remove_children=True, keep_chats=[self.b])
        self.assertEqual({c["id"]: c["outcome"] for c in out["children"]["chats"]}, {self.a: "trashed", self.a1: "trashed", self.b: "kept"})
        self.assertIsNone(await row(self.parent))
        self.assertIsNone(await row(self.a1))
        self.assertIsNotNone(await row(self.b))
        self.assertEqual({e.extra["conversation"]["id"] for e in trash.list_entries(self.user) if e.kind == "conversation"},
                         {self.a, self.a1})                               # the parent itself is deleted, not trashed, as before

    async def test_a_bad_id_is_a_422_and_nothing_is_deleted(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as err:
            await self.delete(self.parent, remove_children=True, keep_chats=[self.other])
        self.assertEqual(err.exception.status_code, 422)
        self.assertIsNotNone(await row(self.parent))
        self.assertIsNotNone(await row(self.a))


# ---------------------------------------------------------------------------------------------------------------------
# 8. a background process's own scratch; the read reach to every descendant
# ---------------------------------------------------------------------------------------------------------------------

class TestProcessScratch(unittest.IsolatedAsyncioTestCase):

    async def test_a_process_writes_its_log_in_its_own_folder_and_is_told_it(self):
        from core.db.repository import ProcessRepo
        from core.db.session import AsyncSessionLocal
        from core.shell.executor import ShellExecutor
        user = await new_user("pp")
        starter = get_user_root(user) / "projects" / "p" / ".eva" / "scratch" / "chats" / "abc"
        starter.mkdir(parents=True)
        out = await ShellExecutor.start_background([sys.executable, "-c", "import os; print(os.environ['EVA_SCRATCH'])"], user_id=user,
                                                   explicit_cwd=str(starter), scratch_dir=str(starter))
        folder = starter / "processes" / out["process_id"]
        self.assertEqual((out["scratch"], out["log_path"]), (str(folder), str(folder / "output.log")))
        for _ in range(200):
            if (folder / "output.log").exists() and (folder / "output.log").read_text().strip():
                break
            await asyncio.sleep(0.05)
        self.assertEqual((folder / "output.log").read_text().strip(), str(folder))
        # once it has ended and its time is up, its folder goes with its log
        async with AsyncSessionLocal() as db:
            await ProcessRepo.mark_status(db, out["process_id"], "exited", exit_code=0)
        for _ in range(100):                               # Windows: the log is free once the process has closed it
            async with AsyncSessionLocal() as db:
                with patch("core.db.repository.datetime") as dt:
                    dt.now.return_value = datetime.now(timezone.utc) + timedelta(hours=1000)
                    await ProcessRepo.purge_old_terminal(db, retention_hours=1)
            if not folder.exists():
                break
            await asyncio.sleep(0.05)
        self.assertFalse(folder.exists())

    async def test_without_a_scratch_folder_it_logs_where_it_always_did(self):
        from core.shell.executor import ShellExecutor
        user = await new_user("pp")
        out = await ShellExecutor.start_background([sys.executable, "-c", "print(1)"], user_id=user)
        self.assertNotIn("scratch", out)
        self.assertIn("_background_logs", out["log_path"])

    def test_the_starters_folder_is_named_without_making_it(self):
        run = SimpleNamespace(user_id="u1", conversation_id="c1", project_workspace=None, execution_mode="conversational")
        root = scratch.process_root(run)
        self.assertTrue(root.endswith(os.path.join("chats", "c1")))
        self.assertFalse(pathlib.Path(root).exists())
        self.assertIsNone(scratch.process_root(None))
        self.assertIsNone(scratch.process_root(SimpleNamespace(user_id=None)))

    def test_a_running_process_folder_is_never_cleared(self):
        user = f"pp{uuid.uuid4().hex[:8]}"
        folder = get_user_root(user) / "projects" / "p1"
        run = SimpleNamespace(user_id=user, conversation_id="c1", project_workspace=str(folder), execution_mode="conversational",
                              execution_id="e1")
        proc = scratch.own_dir(run) / "processes" / "p-1"
        write(proc / "output.log")
        write(scratch.own_dir(run) / "raw.csv")
        out = scratch.clear(run, everything=True, processes=[proc])
        self.assertEqual(out["cleared"], ["raw.csv"])
        self.assertIn("background process", out["skipped"][0]["why"])
        self.assertTrue((proc / "output.log").exists())

    async def test_the_running_process_folders_are_found_from_their_rows(self):
        from core.db.repository import ProcessRepo
        from core.db.session import AsyncSessionLocal
        user = await new_user("pp")
        pid = str(uuid.uuid4())
        mine = get_user_root(user) / "x" / "processes" / pid
        async with AsyncSessionLocal() as db:
            await ProcessRepo.create(db, user_id=user, command=["a"], cwd=".", log_path=str(mine / "output.log"), pid=1, process_id=pid)
            await ProcessRepo.create(db, user_id=user, command=["b"], cwd=".", log_path=str(get_user_root(user) / "old.log"), pid=2)
        self.assertEqual(await scratch.running_process_dirs(user), [mine])


class TestReadReach(Family):

    async def test_a_grandparent_reads_a_grandchilds_scratch_but_never_writes_it(self):
        run = SimpleNamespace(user_id=self.user, conversation_id=self.parent, project_workspace=None, execution_mode="conversational",
                              execution_id="e1")
        grand = scratch.chat_dir(self.user, self.a1, None)
        target = write(grand / "found.md")
        with patch.object(scratch, "_has_run_going", new=AsyncMock(return_value=False)):
            kids = await scratch.child_chats(run)
            self.assertEqual({k for k, _r in kids}, {scratch.chat_dir(self.user, c, None) for c in (self.a, self.a1, self.b)})
            self.assertIsNone(await scratch.access_denial(run, target, write=False))
            self.assertIsNotNone(await scratch.access_denial(run, target, write=True))
            sibling = SimpleNamespace(user_id=self.user, conversation_id=self.b, project_workspace=None, execution_mode="conversational",
                                      execution_id="e2")
            self.assertIsNotNone(await scratch.access_denial(sibling, target, write=False))      # never a sibling's child


if __name__ == "__main__":
    unittest.main()
