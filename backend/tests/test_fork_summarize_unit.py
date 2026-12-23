# tests/test_fork_summarize_unit.py
"""
TR-08: fork a conversation, and "Summarize from here".

  * fork       a copy of the record up to a turn (sequence numbers and ids kept), effects marked inherited, no restore points,
               the project and system prompt inherited by the endpoint, the attachment links up to the point, the parent untouched
  * summarize  a range compaction replaces the turns from a message on, what the model reads; the messages stay visible

Run with:
    pytest tests/test_fork_summarize_unit.py -v
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from core.record import fork, history, layout, summarize_from, view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter
from core.restore import rewind
from core.restore.hook import store_for
from tests.restore_support import RestoreEnv
from tests.test_record_history_unit import _build
from tests.test_rewind_unit import RewindEnv, texts


class ForkEnv(RewindEnv):
    def fork_ref(self, conv_id, project=None):
        return StreamRef.conversation(self.user, conv_id, project)

    def copy(self, from_message, include_turn=True, new_conv="forked-1"):
        point = fork.fork_point(self.ref, from_message, include_turn)
        info = fork.copy_record(self.ref, self.user, new_conv, None, point["cut_seq"], {"conversation_id": self.conv})
        return point, info, self.fork_ref(new_conv)

    async def three_turns(self):
        ids = []
        for n in ("one", "two", "three"):
            rid, _ = await self.turn(n)
            await self.answer(f"answer {n}")
            ids.append(rid)
        return ids


class TestForkPoint(ForkEnv):
    async def test_a_message_forks_up_to_the_end_of_its_turn(self):
        r1, r2, r3 = await self.three_turns()
        point = fork.fork_point(self.ref, r2, True)
        rows = [r for r in view.live_records(self.ref) if r["seq"] <= point["cut_seq"]]
        self.assertEqual([r["canon"].get("content") for r in rows if r["kind"] == "user"], ["one", "two"])
        self.assertEqual(rows[-1]["canon"]["content"], "answer two")

    async def test_without_the_turn_it_forks_from_before_it(self):
        r1, r2, r3 = await self.three_turns()
        point = fork.fork_point(self.ref, r2, False)
        rows = [r for r in view.live_records(self.ref) if r["seq"] <= point["cut_seq"]]
        self.assertEqual([r["canon"].get("content") for r in rows if r["kind"] == "user"], ["one"])

    async def test_the_last_turn_forks_to_the_end(self):
        r1, r2, r3 = await self.three_turns()
        self.assertEqual(fork.fork_point(self.ref, r3, True)["cut_seq"], view.last_seq(self.ref))

    async def test_there_must_be_something_to_fork(self):
        r1, r2, r3 = await self.three_turns()
        with self.assertRaises(fork.ForkError) as ctx:
            fork.fork_point(self.ref, r1, False)
        self.assertEqual(ctx.exception.code, "empty_fork")
        with self.assertRaises(fork.ForkError) as ctx:
            fork.fork_point(self.ref, "nope", True)
        self.assertEqual(ctx.exception.code, "message_not_found")


class TestCopy(ForkEnv):
    async def test_the_fork_holds_the_same_records_with_the_same_ids(self):
        r1, r2, r3 = await self.three_turns()
        point, info, fref = self.copy(r2)
        parent = [(r["seq"], r["id"], r["kind"]) for r in view.live_records(self.ref) if r["seq"] <= point["cut_seq"]]
        child = [(r["seq"], r["id"], r["kind"]) for r in view.live_records(fref)]
        self.assertEqual(child, parent)
        self.assertEqual(info["last_seq"], point["cut_seq"])

    async def test_the_parent_is_not_changed(self):
        r1, r2, r3 = await self.three_turns()
        before = [(r["seq"], r["id"]) for r in view.live_records(self.ref)]
        self.copy(r2)
        self.assertEqual([(r["seq"], r["id"]) for r in view.live_records(self.ref)], before)

    async def test_the_fork_goes_its_own_way(self):
        r1, r2, r3 = await self.three_turns()
        point, info, fref = self.copy(r1)
        w = RecordWriter(fref)
        await w.user_message("only in the fork")
        self.assertEqual([r["canon"]["content"] for r in view.live_records(fref) if r["kind"] == "user"], ["one", "only in the fork"])
        self.assertEqual([r["canon"]["content"] for r in view.live_records(self.ref) if r["kind"] == "user"], ["one", "two", "three"])
        self.assertGreater(view.last_seq(fref), point["cut_seq"])

    async def test_the_meta_says_where_it_came_from(self):
        r1, r2, r3 = await self.three_turns()
        _p, _i, fref = self.copy(r1)
        from core.record.backend import get_backend
        meta = get_backend().read_meta(fref)
        self.assertEqual(meta["forked_from"]["conversation_id"], self.conv)
        self.assertEqual(meta["conversation_id"], "forked-1")

    async def test_a_large_value_stored_by_hash_is_readable_in_the_fork(self):
        r1, _ = await self.turn("one")
        big = "x" * 100_000
        await self.writer.model_call({"provider": "p", "model": "m", "text": big})
        point, info, fref = self.copy(r1)
        texts_ = [r["canon"].get("content") for r in view.live_records(fref, resolve=True) if r["kind"] == "model_call"]
        self.assertEqual(texts_, [big])

    async def test_a_cut_made_by_a_rewind_is_respected(self):
        r1, r2, r3 = await self.three_turns()
        await view.truncate_from(self.ref, r3)
        r4, _ = await self.turn("four")
        await self.answer("answer four")
        point, info, fref = self.copy(r4)
        self.assertEqual([r["canon"]["content"] for r in view.live_records(fref) if r["kind"] == "user"], ["one", "two", "four"])

    async def test_a_second_segment_is_trimmed_at_the_point(self):
        with patch("config.settings.TRANSCRIPT_SEGMENT_MAX_RECORDS", 3):
            RecordWriter.for_conversation(self.user, self.conv)
            from core.record import store
            store.reset_for_tests()
            r1, r2, r3 = await self.three_turns()
            point, info, fref = self.copy(r2)
        from core.record import store
        folder = layout.conversation_folder(self.user, "forked-1")
        files = store.segment_files(folder)
        self.assertEqual(len(files), 2)
        self.assertEqual(len(list(store.iter_records_in(files[-1]))), 1)         # the second segment was cut at the point
        self.assertEqual([r["canon"]["content"] for r in view.live_records(fref) if r["kind"] == "user"], ["one", "two"])

    async def test_it_refuses_to_write_over_an_existing_record(self):
        r1, r2, r3 = await self.three_turns()
        self.copy(r1)
        with self.assertRaises(fork.ForkError) as ctx:
            self.copy(r1)
        self.assertEqual(ctx.exception.code, "exists")

    async def test_a_failure_while_copying_leaves_nothing_behind(self):
        r1, r2, r3 = await self.three_turns()
        point = fork.fork_point(self.ref, r1, True)
        with patch("core.record.fork.store.write_meta", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fork.copy_record(self.ref, self.user, "forked-bad", None, point["cut_seq"], {})
        self.assertFalse(layout.conversation_folder(self.user, "forked-bad").exists())


class TestInheritedEffects(ForkEnv):
    async def test_the_fork_never_puts_back_what_the_parent_did(self):
        from core.daemons.registry import daemon_registry
        self.write("a.txt", "original")
        r1, _ = await self.turn("parent turn")
        await self.call("write_file", {"path": "a.txt", "content": "parent change"})
        await self.call("create_daemon_config", {"name": "parent-daemon", "trigger_message": "x"})
        await self.answer()
        point, info, fref = self.copy(r1)
        effects = [r["canon"] for r in view.live_records(fref) if r["kind"] == "effect"]
        self.assertTrue(effects and all(e.get("inherited") for e in effects))
        self.assertFalse(store_for(fref).exists())                          # no restore points were copied
        # the fork does its own work and is rewound to its first turn
        w = RecordWriter(fref)
        rid = await w.user_message("fork turn")
        out = await rewind.rewind(fref, user_id=self.user, to_message_id=r1, mode="conversation_and_changes")
        self.assertEqual(self.read("a.txt"), "parent change")                # the parent's file change is not undone
        self.assertIsNotNone(await daemon_registry.get(self.user, "parent-daemon"))
        self.assertEqual((out["files"], out["entities"]), ([], []))

    async def test_the_preview_in_the_fork_lists_none_of_the_parents_changes(self):
        from core.restore import service
        self.write("a.txt", "original")
        r1, seq = await self.turn("parent turn")
        await self.call("write_file", {"path": "a.txt", "content": "changed"})
        await self.call("create_daemon_config", {"name": "pd", "trigger_message": "x"})
        point, info, fref = self.copy(r1)
        pv = service.preview(fref, seq)
        self.assertEqual((pv["files"], pv["entities"], pv["has_changes"]), ([], [], False))

    async def test_the_carried_actions_come_along(self):
        from tests.test_restore_effects_unit import _External
        from core.tools.dispatcher import ToolDispatcher
        from core.restore import ledger
        r1, _ = await self.turn("one")
        r2, _ = await self.turn("two")
        await ToolDispatcher.execute_tool(call_id="x", tool_name="post_it", arguments={"url": "https://e.test/a"},
                                          tool_classes={"post_it": _External}, execution_metadata={"execution": self.execution()})
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r2, mode="conversation_only")
        r3, _ = await self.turn("three")
        point, info, fref = self.copy(r3)
        self.assertIn("Sent an HTTP POST", ledger.ledger_section(fref))


class TestForkEndpoint(ForkEnv):
    async def make_parent(self, project_id=None, system_prompt="be brief", title="Parent"):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            convo = await DBRepo.create_conversation(db, user_id=self.user, title=title, project_id=project_id)
            convo.system_prompt = system_prompt
            await db.commit()
            await db.refresh(convo)
        return convo

    async def endpoint(self, convo, body):
        from api import conversation_management as cm
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return await cm.fork_conversation(convo.id, body, auth={"user_id": self.user}, db=db)

    async def setup_parent(self, **kw):
        convo = await self.make_parent(**kw)
        self.conv = convo.id
        self.ref = StreamRef.conversation(self.user, convo.id, kw.get("project_id"))
        self.writer = RecordWriter(self.ref)
        return convo

    async def test_the_fork_is_a_new_conversation_with_the_same_prompt_and_a_derived_title(self):
        from api import conversation_management as cm
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        convo = await self.setup_parent()
        r1, _ = await self.turn("one")
        await self.answer()
        r2, _ = await self.turn("two")
        out = await self.endpoint(convo, cm.ForkRequest(from_message_id=r1))
        self.assertNotEqual(out.conversation_id, convo.id)
        self.assertEqual((out.title, out.forked_from_conversation_id, out.forked_from_message_id), ("Parent (fork)", convo.id, r1))
        async with AsyncSessionLocal() as db:
            new = await DBRepo.get_conversation(db, out.conversation_id)
        self.assertEqual((new.system_prompt, new.user_id), ("be brief", self.user))
        fref = StreamRef.conversation(self.user, out.conversation_id)
        self.assertEqual([r["canon"]["content"] for r in view.live_records(fref) if r["kind"] == "user"], ["one"])

    async def test_a_project_conversation_forks_into_the_same_project(self):
        from api import conversation_management as cm
        convo = await self.setup_parent(project_id="proj-1")
        r1, _ = await self.turn("one")
        await self.answer()
        out = await self.endpoint(convo, cm.ForkRequest(from_message_id=r1))
        self.assertEqual(out.project_id, "proj-1")
        folder = layout.conversation_folder(self.user, out.conversation_id, "proj-1")
        self.assertIn("projects", folder.parts)
        self.assertTrue(folder.is_dir())

    async def test_attachment_links_up_to_the_point_are_copied(self):
        from api import conversation_management as cm
        from core.db.repository import ConversationAttachmentRepo
        from core.db.session import AsyncSessionLocal
        convo = await self.setup_parent()
        r1, _ = await self.turn("one")
        await self.answer()
        r2, _ = await self.turn("two")
        async with AsyncSessionLocal() as db:
            await ConversationAttachmentRepo.create(db, convo.id, self.user, "file", attachment_id="att-1", message_id=r1)
            await ConversationAttachmentRepo.create(db, convo.id, self.user, "file", attachment_id="att-2", message_id=r2)
            await ConversationAttachmentRepo.create(db, convo.id, self.user, "file", attachment_id="att-3")
        out = await self.endpoint(convo, cm.ForkRequest(from_message_id=r1))
        async with AsyncSessionLocal() as db:
            links = await ConversationAttachmentRepo.list_for_conversation(db, out.conversation_id)
        self.assertEqual(sorted(l.attachment_id for l in links), ["att-1", "att-3"])

    async def test_a_fork_made_while_a_response_is_running_is_refused(self):
        from api import conversation_management as cm
        from core.execution.models import ExecutionStatus
        convo = await self.setup_parent()
        r1, _ = await self.turn("one")
        registry = MagicMock()
        registry.get_latest = MagicMock(return_value=SimpleNamespace(status=ExecutionStatus.RUNNING))
        with patch("core.execution.execution_registry", registry):
            with self.assertRaises(HTTPException) as ctx:
                await self.endpoint(convo, cm.ForkRequest(from_message_id=r1))
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (409, "busy"))

    async def test_an_unknown_message_is_a_404_and_an_empty_fork_a_422(self):
        from api import conversation_management as cm
        convo = await self.setup_parent()
        r1, _ = await self.turn("one")
        with self.assertRaises(HTTPException) as ctx:
            await self.endpoint(convo, cm.ForkRequest(from_message_id="nope"))
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:
            await self.endpoint(convo, cm.ForkRequest(from_message_id=r1, include_turn=False))
        self.assertEqual(ctx.exception.status_code, 422)

    async def test_a_failed_copy_leaves_no_conversation_and_no_folder(self):
        from api import conversation_management as cm
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        from sqlalchemy import select
        from core.db.models import Conversation
        convo = await self.setup_parent()
        r1, _ = await self.turn("one")
        await self.answer()
        with patch("core.record.fork.copy_record", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                await self.endpoint(convo, cm.ForkRequest(from_message_id=r1))
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(Conversation).where(Conversation.user_id == self.user))).scalars().all()
        self.assertEqual([c.id for c in rows], [convo.id])

    async def test_a_title_can_be_given(self):
        from api import conversation_management as cm
        convo = await self.setup_parent()
        r1, _ = await self.turn("one")
        await self.answer()
        out = await self.endpoint(convo, cm.ForkRequest(from_message_id=r1, title="Try another way"))
        self.assertEqual(out.title, "Try another way")


class TestScratchCopy(ForkEnv):
    """A fork of a conversation with no project gets its own copy of the scratch folder, as it was at the fork point."""

    def scratch(self, conv=None):
        from utils.workspace import get_conversation_dir
        return str(get_conversation_dir(self.user, conv or self.conv))

    def spath(self, rel, conv=None):
        return os.path.join(self.scratch(conv), rel)

    def sread(self, rel, conv=None):
        with open(self.spath(rel, conv), encoding="utf-8") as fh:
            return fh.read()

    def swrite(self, rel, text, conv=None):
        path = self.spath(rel, conv)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    async def tool(self, name, args):
        return await self.call(name, args, execution=self.execution(project_workspace=None))

    async def shell(self, line):
        cmd = ["cmd", "/c", line] if os.name == "nt" else ["sh", "-c", line]
        return await self.call("shell", {"cmd": cmd, "timeout": 30}, execution=self.execution(project_workspace=None))

    def fork_files(self, from_message, include_turn=True, new_conv="forked-files", patterns=()):
        from core.record import fork_files
        point = fork.fork_point(self.ref, from_message, include_turn)
        return fork_files.copy_scratch_folder(self.ref, user_id=self.user, new_conversation_id=new_conv,
                                              next_turn_seq=point["next_turn_seq"], user_patterns=list(patterns)), new_conv

    async def test_the_next_turn_is_known(self):
        r1, _ = await self.turn("one")
        r2, s2 = await self.turn("two")
        self.assertEqual(fork.fork_point(self.ref, r1, True)["next_turn_seq"], s2)
        self.assertIsNone(fork.fork_point(self.ref, r2, True)["next_turn_seq"])

    async def test_the_copy_is_isolated_in_both_directions(self):
        r1, _ = await self.turn("one")
        await self.tool("write_file", {"path": "a.txt", "content": "first"})
        out, new = self.fork_files(r1)
        self.assertEqual(out["copied"], 1)
        await self.tool("write_file", {"path": "a.txt", "content": "parent later"})
        self.assertEqual(self.sread("a.txt", new), "first")                   # the parent's later edit does not reach the fork
        self.swrite("a.txt", "fork edit", new)
        self.assertEqual(self.sread("a.txt"), "parent later")                 # nor the other way round

    async def test_the_copy_is_how_the_folder_was_at_the_fork_point(self):
        r1, _ = await self.turn("one")
        await self.tool("write_file", {"path": "a.txt", "content": "v1"})
        await self.answer()
        r2, _ = await self.turn("two")
        await self.tool("write_file", {"path": "a.txt", "content": "v2"})
        await self.tool("write_file", {"path": "b.txt", "content": "made in turn two"})
        out, new = self.fork_files(r1)
        self.assertEqual(self.sread("a.txt", new), "v1")                      # rolled back to the fork point
        self.assertFalse(os.path.exists(self.spath("b.txt", new)))            # not there yet at that point
        self.assertEqual(out["rolled_back"], 2)
        self.assertEqual(self.sread("a.txt"), "v2")                           # the parent is untouched
        self.assertEqual(self.sread("b.txt"), "made in turn two")

    async def test_a_file_deleted_after_the_fork_point_is_in_the_copy(self):
        r1, _ = await self.turn("one")
        await self.tool("write_file", {"path": "a.txt", "content": "keep me"})
        r2, _ = await self.turn("two")
        await self.tool("delete_file", {"path": "a.txt"})
        out, new = self.fork_files(r1)
        self.assertEqual(self.sread("a.txt", new), "keep me")

    async def test_a_fork_from_the_last_turn_is_the_folder_as_it_is(self):
        r1, _ = await self.turn("one")
        await self.tool("write_file", {"path": "a.txt", "content": "now"})
        out, new = self.fork_files(r1)
        self.assertEqual((self.sread("a.txt", new), out["rolled_back"]), ("now", 0))

    async def test_the_parents_folder_is_only_read(self):
        r1, _ = await self.turn("one")
        await self.tool("write_file", {"path": "a.txt", "content": "v1"})
        r2, _ = await self.turn("two")
        await self.tool("write_file", {"path": "a.txt", "content": "v2"})
        before = sorted((root, tuple(sorted(files))) for root, _d, files in os.walk(self.scratch()))
        self.fork_files(r1)
        self.assertEqual(sorted((root, tuple(sorted(files))) for root, _d, files in os.walk(self.scratch())), before)
        self.assertEqual(self.sread("a.txt"), "v2")

    async def test_protected_files_are_left_out_and_listed(self):
        r1, _ = await self.turn("one")
        await self.tool("write_file", {"path": "a.txt", "content": "fine"})
        self.swrite(".env", "SECRET=1")
        out, new = self.fork_files(r1)
        self.assertEqual(out["skipped_protected"], [".env"])
        self.assertFalse(os.path.exists(self.spath(".env", new)))
        self.assertTrue(os.path.exists(self.spath("a.txt", new)))

    async def test_dependency_folders_and_big_files_are_left_out(self):
        r1, _ = await self.turn("one")
        self.swrite("node_modules/x.js", "x")
        self.swrite("big.bin", "x" * 5000)
        self.swrite("ok.txt", "ok")
        with patch("config.settings.RESTORE_MAX_FILE_BYTES", 1000):
            out, new = self.fork_files(r1)
        self.assertTrue(os.path.exists(self.spath("ok.txt", new)))
        self.assertFalse(os.path.exists(self.spath("node_modules", new)))
        self.assertFalse(os.path.exists(self.spath("big.bin", new)))
        self.assertEqual(out["skipped_large"], 1)

    async def test_the_copy_stops_at_the_size_limit_and_says_so(self):
        r1, _ = await self.turn("one")
        for i in range(5):
            self.swrite(f"f{i}.txt", "x" * 100)
        with patch("config.settings.FORK_COPY_MAX_BYTES", 250):
            out, new = self.fork_files(r1)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["copied"], 2)

    async def test_a_file_a_shell_command_changed_without_an_earlier_copy_is_listed_as_may_differ(self):
        self.swrite("old.txt", "precious")
        r1, _ = await self.turn("one")
        r2, _ = await self.turn("two")
        await self.shell("echo overwritten by a command> old.txt")
        out, new = self.fork_files(r1)
        self.assertEqual(out["may_differ"], ["old.txt"])

    async def test_with_the_baseline_that_file_is_rolled_back(self):
        self.swrite("old.txt", "precious")
        r1, _ = await self.turn("one")
        r2, _ = await self.turn("two")
        with patch("config.settings.RESTORE_BASELINE_ENABLED", True):
            await self.shell("echo overwritten by a command> old.txt")
        out, new = self.fork_files(r1)
        self.assertEqual(self.sread("old.txt", new), "precious")
        self.assertEqual(out["may_differ"], [])

    async def test_a_failure_leaves_no_half_copied_folder_and_does_not_raise(self):
        r1, _ = await self.turn("one")
        await self.tool("write_file", {"path": "a.txt", "content": "x"})
        with patch("core.record.fork_files._copy", side_effect=OSError("disk full")):
            out, new = self.fork_files(r1, new_conv="forked-failed")
        self.assertIn("disk full", out["error"])
        self.assertEqual(out["copied"], 0)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.scratch()), "forked-failed")))

    async def test_a_conversation_that_never_made_a_folder_copies_nothing(self):
        import shutil
        r1, _ = await self.turn("one")
        shutil.rmtree(self.scratch(), ignore_errors=True)
        out, new = self.fork_files(r1)
        self.assertEqual((out["copied"], out["error"]), (0, None))


class TestScratchCopyEndpoint(ForkEnv):
    async def parent(self, project_id=None):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            convo = await DBRepo.create_conversation(db, user_id=self.user, title="P", project_id=project_id)
        self.conv = convo.id
        self.ref = StreamRef.conversation(self.user, convo.id, project_id)
        self.writer = RecordWriter(self.ref)
        return convo

    async def fork_endpoint(self, convo, message):
        from api import conversation_management as cm
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return await cm.fork_conversation(convo.id, cm.ForkRequest(from_message_id=message), auth={"user_id": self.user}, db=db)

    async def test_a_conversation_with_no_project_gets_a_copy_and_the_response_says_what(self):
        from utils.workspace import get_conversation_dir
        convo = await self.parent()
        r1, _ = await self.turn("one")
        await self.call("write_file", {"path": "a.txt", "content": "hello"}, execution=self.execution(project_workspace=None))
        await self.answer()
        out = await self.fork_endpoint(convo, r1)
        self.assertEqual(out.files["copied"], 1)
        with open(os.path.join(str(get_conversation_dir(self.user, out.conversation_id)), "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "hello")

    async def test_a_project_conversation_copies_nothing(self):
        convo = await self.parent(project_id="proj-9")
        r1, _ = await self.turn("one")
        await self.answer()
        out = await self.fork_endpoint(convo, r1)
        self.assertEqual(out.files, {})

    async def test_a_file_copy_that_fails_does_not_fail_the_fork(self):
        convo = await self.parent()
        r1, _ = await self.turn("one")
        await self.answer()
        await self.call("write_file", {"path": "a.txt", "content": "x"}, execution=self.execution(project_workspace=None))
        with patch("core.record.fork_files._copy", side_effect=OSError("disk full")):
            out = await self.fork_endpoint(convo, r1)
        self.assertIn("disk full", out.files["error"])
        fref = StreamRef.conversation(self.user, out.conversation_id)
        self.assertEqual([r["canon"]["content"] for r in view.live_records(fref) if r["kind"] == "user"], ["one"])

    async def test_a_fork_that_fails_later_removes_the_copied_folder_too(self):
        from utils.workspace import get_conversation_dir
        from core.db.repository import ConversationAttachmentRepo
        convo = await self.parent()
        r1, _ = await self.turn("one")
        await self.call("write_file", {"path": "a.txt", "content": "hello"}, execution=self.execution(project_workspace=None))
        await self.answer()

        async def boom(*a, **k):
            raise OSError("attachments broke")
        with patch.object(ConversationAttachmentRepo, "list_for_conversation", new=boom):
            with self.assertRaises(OSError):
                await self.fork_endpoint(convo, r1)
        parent_dir = str(get_conversation_dir(self.user, convo.id))
        siblings = [d for d in os.listdir(os.path.dirname(parent_dir)) if d != convo.id]
        self.assertEqual(siblings, [])


# ---------------------------------------------------------------------------------------------------------
# summarize from here
# ---------------------------------------------------------------------------------------------------------

class TestRangeSummaryInHistory(RewindEnv):
    async def turns(self, n):
        out = []
        for i in range(n):
            rid, seq = await self.turn(f"q{i}")
            await self.answer(f"a{i}")
            out.append((rid, seq))
        return out

    async def test_the_summary_replaces_the_range_and_earlier_turns_stay_verbatim(self):
        t = await self.turns(4)
        await self.writer.compaction(summary_text="the middle", covers_from_seq=t[1][1], covers_to_seq=view.last_seq(self.ref), mode="range")
        h = await _build(self.writer)
        content = texts(h.messages)
        self.assertEqual(content[:2], ["q0", "a0"])
        self.assertEqual(content[2], f"{history.RANGE_SUMMARY_HEADER}\nthe middle")
        self.assertEqual(len(content), 3)
        self.assertIsNone(h.summary)                         # it is not the system-prompt summary

    async def test_turns_after_the_range_are_read_after_the_summary(self):
        t = await self.turns(3)
        await self.writer.compaction(summary_text="middle", covers_from_seq=t[1][1], covers_to_seq=view.last_seq(self.ref), mode="range")
        await self.turn("q-after")
        h = await _build(self.writer)
        self.assertEqual([c.split("\n")[0] if c.startswith("[") else c for c in texts(h.messages)],
                         ["q0", "a0", history.RANGE_SUMMARY_HEADER, "q-after"])

    async def test_the_message_list_still_shows_every_message(self):
        t = await self.turns(3)
        before = [r.id for r in view.all_messages(self.ref, with_notices=True)]
        await self.writer.compaction(summary_text="middle", covers_from_seq=t[1][1], covers_to_seq=view.last_seq(self.ref), mode="range")
        after = view.all_messages(self.ref, with_notices=True)
        self.assertEqual([r.id for r in after if r.type != "summary"], before)          # every message is still there ...
        self.assertEqual([r.type for r in after].count("summary"), 1)                  # ... and one row marks where the summary starts

    async def test_a_usual_summary_that_covers_the_range_wins(self):
        t = await self.turns(4)
        await self.writer.compaction(summary_text="range", covers_from_seq=t[1][1], covers_to_seq=t[2][1] + 1, mode="range")
        await self.writer.compaction(summary_text="prefix", covers_from_seq=1, covers_to_seq=t[2][1] + 1)
        h = await _build(self.writer)
        self.assertEqual(h.summary, "prefix")
        self.assertFalse(any(history.RANGE_SUMMARY_HEADER in c for c in texts(h.messages)))

    async def test_a_usual_summary_that_covers_only_the_start_of_the_range_keeps_the_rest_verbatim(self):
        t = await self.turns(4)
        await self.writer.compaction(summary_text="range", covers_from_seq=t[1][1], covers_to_seq=view.last_seq(self.ref), mode="range")
        await self.writer.compaction(summary_text="prefix", covers_from_seq=1, covers_to_seq=t[2][1] - 1)    # up to the end of turn 2
        h = await _build(self.writer)
        content = texts(h.messages)
        self.assertEqual(h.summary, "prefix")
        self.assertEqual(content, ["q2", "a2", "q3", "a3"])
        self.assertFalse(any(history.RANGE_SUMMARY_HEADER in c for c in content))

    async def test_a_newer_range_replaces_an_older_one_inside_it(self):
        t = await self.turns(5)
        await self.writer.compaction(summary_text="old", covers_from_seq=t[3][1], covers_to_seq=view.last_seq(self.ref), mode="range")
        await self.writer.compaction(summary_text="new", covers_from_seq=t[1][1], covers_to_seq=view.last_seq(self.ref) - 1, mode="range")
        h = await _build(self.writer)
        summaries = [c for c in texts(h.messages) if c.startswith(history.RANGE_SUMMARY_HEADER)]
        self.assertEqual(summaries, [f"{history.RANGE_SUMMARY_HEADER}\nnew"])

    async def test_a_rewind_to_before_the_range_removes_its_summary(self):
        t = await self.turns(3)
        await self.writer.compaction(summary_text="middle", covers_from_seq=t[1][1], covers_to_seq=view.last_seq(self.ref), mode="range")
        await view.truncate_from(self.ref, t[1][0])
        self.assertEqual([r for r in view.live_records(self.ref) if r["kind"] == "compaction"], [])
        h = await _build(self.writer)
        self.assertEqual(texts(h.messages), ["q0", "a0"])

    async def test_a_note_is_read_in_the_user_role_where_it_was_written(self):
        t = await self.turns(1)
        await self.writer.note("something happened")
        await self.turn("next")
        h = await _build(self.writer)
        self.assertEqual(texts(h.messages)[2], f"{history.NOTE_HEADER}\nsomething happened")


class TestSummarizeFrom(RewindEnv):
    SESSION = {"provider": "p", "model": "m", "api_key": "k", "fallback_chain": []}

    async def run_sf(self, message, text="a short summary", session=None, **kw):
        with patch("core.memory.summarizer.summarise", new=AsyncMock(return_value=text)) as fake:
            out = await summarize_from.summarize_from(self.ref, user_id=self.user, from_message_id=message,
                                                      session=session or self.SESSION)
        self.fake = fake
        return out

    async def three(self):
        ids = []
        for n in ("one", "two", "three"):
            rid, _ = await self.turn(n)
            await self.answer(f"answer {n}")
            ids.append(rid)
        return ids

    async def test_it_writes_a_range_summary_from_the_chosen_turn_to_the_end(self):
        r1, r2, r3 = await self.three()
        out = await self.run_sf(r2)
        self.assertEqual((out["summary"], out["from_message_id"]), ("a short summary", r2))
        comp = [r for r in view.live_records(self.ref) if r["kind"] == "compaction"][0]["canon"]
        self.assertEqual((comp["mode"], comp["covers_to_seq"]), ("range", view.last_seq(self.ref) - 1))
        h = await _build(self.writer)
        self.assertEqual(texts(h.messages), ["one", "answer one", f"{history.RANGE_SUMMARY_HEADER}\na short summary"])

    async def test_the_summariser_gets_only_the_chosen_stretch(self):
        r1, r2, r3 = await self.three()
        await self.run_sf(r2)
        transcript = self.fake.await_args.kwargs["transcript"]
        self.assertIn("USER: two", transcript)
        self.assertIn("USER: three", transcript)
        self.assertNotIn("USER: one", transcript)
        self.assertIsNone(self.fake.await_args.kwargs["previous_summary"])

    async def test_files_and_everything_else_are_untouched(self):
        self.write("a.txt", "x")
        r1, _ = await self.turn("one")
        await self.call("write_file", {"path": "a.txt", "content": "changed"})
        await self.answer()
        before = self.effects()
        await self.run_sf(r1)
        self.assertEqual(self.read("a.txt"), "changed")
        self.assertEqual(self.effects(), before)

    async def test_a_part_a_summary_already_covers_cannot_be_summarised_again(self):
        r1, r2, r3 = await self.three()
        await self.writer.compaction(summary_text="old", covers_from_seq=1, covers_to_seq=view.last_seq(self.ref) - 2)
        with self.assertRaises(summarize_from.SummarizeError) as ctx:
            await self.run_sf(r1)
        self.assertEqual(ctx.exception.code, "already_summarised")

    async def test_it_needs_a_model_and_a_real_message_and_a_real_summary(self):
        r1, r2, r3 = await self.three()
        with self.assertRaises(summarize_from.SummarizeError) as ctx:
            await self.run_sf(r2, session={"x": 1})
        self.assertEqual(ctx.exception.code, "no_model")
        with self.assertRaises(summarize_from.SummarizeError) as ctx:
            await self.run_sf("nope")
        self.assertEqual(ctx.exception.code, "message_not_found")
        with self.assertRaises(summarize_from.SummarizeError) as ctx:
            await self.run_sf(r2, text="   ")
        self.assertEqual(ctx.exception.code, "empty_summary")
        self.assertEqual([r for r in view.live_records(self.ref) if r["kind"] == "compaction"], [])

    async def test_a_running_response_is_stopped_first(self):
        r1, r2, r3 = await self.three()
        with patch("core.restore.rewind.stop_running_work", new=AsyncMock(return_value=0)) as stop:
            await self.run_sf(r2)
        stop.assert_awaited_once_with(self.conv)

    async def test_the_endpoint_returns_the_summary_and_turns_failures_into_errors(self):
        from api import conversation_management as cm
        r1, r2, r3 = await self.three()
        convo = SimpleNamespace(id=self.conv, user_id=self.user, project_id=None)
        set_session = patch("config.settings.get_user_session", return_value=self.SESSION)
        with patch.object(cm.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=convo)), set_session, \
                patch("core.memory.summarizer.summarise", new=AsyncMock(return_value="done")):
            out = await cm.summarize_from(self.conv, cm.SummarizeFromRequest(from_message_id=r2), auth={"user_id": self.user}, db=MagicMock())
            self.assertEqual((out["summary"], out["records"] >= 4), ("done", True))
            with self.assertRaises(HTTPException) as ctx:
                await cm.summarize_from(self.conv, cm.SummarizeFromRequest(from_message_id="nope"), auth={"user_id": self.user}, db=MagicMock())
            self.assertEqual(ctx.exception.status_code, 404)
        with patch.object(cm.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=convo)), set_session, \
                patch("core.memory.summarizer.summarise", new=AsyncMock(side_effect=RuntimeError("provider down"))):
            with self.assertRaises(HTTPException) as ctx:
                await cm.summarize_from(self.conv, cm.SummarizeFromRequest(from_message_id=r3), auth={"user_id": self.user}, db=MagicMock())
            self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (502, "summary_failed"))
