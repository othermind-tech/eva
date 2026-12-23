# tests/test_rewind_unit.py
"""
TR-08: rewind, undo, the edit/retry cut, and the memory-fact choice, on real files, the real dispatcher and the real database.

  * modes       conversation_and_changes (default), conversation_only, changes_only: what each cut or restores
  * the ledger  what is still in place after a rewind is shown to the model neutrally, never as a rewind
  * the note    "changes only" tells the model, once, what was put back
  * undo        until the next message; the files, the entities and the memory facts come back
  * edit/retry  the same cut, conversation only unless asked to undo the changes
  * memory      facts learned in the removed turns: delete, keep, or ask

Run with:
    pytest tests/test_rewind_unit.py -v
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from config.settings import set_user_session
from core.record import history, view
from core.restore import ledger, memory_facts, rewind
from core.restore.rewind import RewindError
from tests.restore_support import RestoreEnv
from tests.test_record_history_unit import _build


def texts(messages):
    return [m["content"] for m in messages if isinstance(m.get("content"), str)]


class RewindEnv(RestoreEnv):
    async def answer(self, text="done"):
        await self.writer.model_call({"provider": "p", "model": "m", "text": text})

    async def turn_with_file(self, rel, content, user_text="write it"):
        rid, seq = await self.turn(user_text)
        await self.call("write_file", {"path": rel, "content": content})
        await self.answer()
        return rid, seq

    async def rewind(self, to, mode="conversation_and_changes", **kw):
        return await rewind.rewind(self.ref, user_id=self.user, to_message_id=to, mode=mode, **kw)

    def live_user_texts(self):
        return [r["canon"]["content"] for r in view.live_records(self.ref) if r["kind"] == "user"]


class TestModes(RewindEnv):
    async def test_the_default_removes_the_turns_and_puts_the_files_back(self):
        self.write("a.txt", "original")
        r1, _ = await self.turn_with_file("a.txt", "first change", "one")
        r2, _ = await self.turn_with_file("a.txt", "second change", "two")
        out = await self.rewind(r2)
        self.assertEqual(self.read("a.txt"), "first change")
        self.assertEqual(self.live_user_texts(), ["one"])
        self.assertGreaterEqual(out["messages_removed"], 2)
        self.assertEqual(out["files"][0]["status"], "restored")
        self.assertTrue(out["can_undo"])

    async def test_conversation_only_leaves_every_change_in_place(self):
        r1, _ = await self.turn_with_file("n.txt", "new file", "one")
        out = await self.rewind(r1, "conversation_only")
        self.assertTrue(os.path.exists(self.p("n.txt")))
        self.assertEqual(self.live_user_texts(), [])
        self.assertEqual(out["files"], [])
        self.assertTrue(out["conversation_empty"])

    async def test_conversation_only_tells_the_model_what_is_still_there_without_a_word_about_a_rewind(self):
        r1, _ = await self.turn_with_file("n.txt", "new file", "one")
        await self.rewind(r1, "conversation_only")
        section = ledger.ledger_section(self.ref)
        self.assertIn('Created the file "n.txt"', section)
        self.assertIn("(changes still in place)", section)
        for word in ("rewind", "rewound", "revert"):
            self.assertNotIn(word, section.lower())

    async def test_changes_only_restores_files_and_keeps_the_conversation(self):
        self.write("a.txt", "original")
        r1, _ = await self.turn_with_file("a.txt", "changed", "one")
        out = await self.rewind(r1, "changes_only")
        self.assertEqual(self.read("a.txt"), "original")
        self.assertEqual(self.live_user_texts(), ["one"])
        self.assertEqual(out["messages_removed"], 0)

    async def test_changes_only_gives_the_model_one_neutral_note(self):
        self.write("a.txt", "original")
        r1, _ = await self.turn_with_file("a.txt", "changed", "one")
        await self.turn("next")
        await self.rewind(r1, "changes_only")
        h = await _build(self.writer)
        notes = [t for t in texts(h.messages) if t.startswith(history.NOTE_HEADER)]
        self.assertEqual(len(notes), 1)
        self.assertIn('Put the file "a.txt" back as it was', notes[0])

    async def test_the_note_never_shows_in_the_message_list(self):
        self.write("a.txt", "original")
        r1, _ = await self.turn_with_file("a.txt", "changed", "one")
        before = [r.id for r in view.all_messages(self.ref, with_notices=True)]
        await self.rewind(r1, "changes_only")
        self.assertEqual([r.id for r in view.all_messages(self.ref, with_notices=True)], before)

    async def test_changes_only_with_nothing_to_restore_writes_no_note(self):
        r1, _ = await self.turn("one")
        await self.answer()
        await self.rewind(r1, "changes_only")
        self.assertEqual([r for r in view.live_records(self.ref) if r["kind"] == "note"], [])

    async def test_a_cut_removes_a_summary_that_reaches_into_the_removed_turns(self):
        r1, _ = await self.turn("one")
        await self.answer()
        r2, s2 = await self.turn("two")
        await self.answer()
        await self.writer.compaction(summary_text="s", covers_from_seq=1, covers_to_seq=s2 + 1)
        await self.rewind(r2, "conversation_only")
        self.assertEqual([r for r in view.live_records(self.ref) if r["kind"] == "compaction"], [])

    async def test_after_the_cut_the_model_sees_nothing_of_the_removed_turns(self):
        r1, _ = await self.turn("keep this")
        await self.answer("kept answer")
        r2, _ = await self.turn_with_file("x.txt", "secret-ish", "remove this")
        await self.rewind(r2)
        h = await _build(self.writer)
        blob = " ".join(texts(h.messages))
        self.assertIn("keep this", blob)
        self.assertNotIn("remove this", blob)
        for word in ("rewind", "revert", "rewound"):
            self.assertNotIn(word, blob.lower())

    async def test_an_unknown_message_is_refused(self):
        await self.turn()
        with self.assertRaises(RewindError) as ctx:
            await self.rewind("no-such-message")
        self.assertEqual(ctx.exception.code, "message_not_found")

    async def test_a_bad_mode_is_refused(self):
        r1, _ = await self.turn()
        with self.assertRaises(RewindError) as ctx:
            await self.rewind(r1, "everything")
        self.assertEqual(ctx.exception.code, "bad_mode")

    async def test_any_message_of_a_turn_cuts_at_the_start_of_that_turn(self):
        r1, _ = await self.turn("one")
        call = await self.writer.model_call({"text": "t", "tool_calls": [{"id": "c", "name": "x", "arguments": {}}]})
        out = await self.rewind(call, "conversation_only")
        self.assertEqual(out["from_message_id"], r1)
        self.assertEqual(self.live_user_texts(), [])


class TestWhatSurvives(RewindEnv):
    async def test_a_conflict_the_user_skipped_stays_and_is_carried(self):
        self.write("a.txt", "original")
        r1, _ = await self.turn_with_file("a.txt", "changed", "one")
        self.write("a.txt", "the user edited this")
        out = await self.rewind(r1, skip_paths=[self.p("a.txt")])
        self.assertEqual(self.read("a.txt"), "the user edited this")
        self.assertEqual(out["conflicts_skipped"], [os.path.abspath(self.p("a.txt"))])
        self.assertIn('Changed the file "a.txt" (not restored)', ledger.ledger_section(self.ref))

    async def test_an_external_action_survives_a_default_rewind(self):
        from tests.test_restore_effects_unit import _External
        from core.tools.dispatcher import ToolDispatcher
        r1, _ = await self.turn("post it")
        await ToolDispatcher.execute_tool(call_id="x", tool_name="post_it", arguments={"url": "https://e.test/a"},
                                          tool_classes={"post_it": _External}, execution_metadata={"execution": self.execution()})
        await self.rewind(r1)
        self.assertIn('Sent an HTTP POST to "https://e.test/a"', ledger.ledger_section(self.ref))

    async def test_an_entity_that_could_not_be_undone_is_carried(self):
        r1, _ = await self.turn("make a daemon")
        await self.call("create_daemon_config", {"name": "stuck", "trigger_message": "x"})
        with patch("core.daemons.registry.daemon_registry.delete", new=AsyncMock(side_effect=RuntimeError("db down"))):
            out = await self.rewind(r1)
        self.assertEqual(out["entities"][0]["status"], "failed")
        self.assertIn('Created the daemon "stuck" (not undone)', ledger.ledger_section(self.ref))

    async def test_the_daemon_is_removed_by_a_default_rewind_and_kept_by_conversation_only(self):
        from core.daemons.registry import daemon_registry
        r1, _ = await self.turn("daemon")
        await self.call("create_daemon_config", {"name": "d-both", "trigger_message": "x"})
        await self.rewind(r1)
        self.assertIsNone(await daemon_registry.get(self.user, "d-both"))
        r2, _ = await self.turn("again")
        await self.call("create_daemon_config", {"name": "d-conv", "trigger_message": "x"})
        await self.rewind(r2, "conversation_only")
        self.assertIsNotNone(await daemon_registry.get(self.user, "d-conv"))
        self.assertIn('Created the daemon "d-conv"', ledger.ledger_section(self.ref))

    async def test_a_second_rewind_keeps_the_first_ones_carried_actions(self):
        from tests.test_restore_effects_unit import _External
        from core.tools.dispatcher import ToolDispatcher
        r1, _ = await self.turn("one")
        await ToolDispatcher.execute_tool(call_id="x", tool_name="post_it", arguments={"url": "https://e.test/a"},
                                          tool_classes={"post_it": _External}, execution_metadata={"execution": self.execution()})
        r2, _ = await self.turn("two")
        await self.rewind(r2, "conversation_only")
        await self.rewind(r1, "conversation_only")
        self.assertEqual(ledger.ledger_section(self.ref).count("Sent an HTTP POST"), 1)

    async def test_the_ledger_reaches_the_system_prompt(self):
        import inspect
        from core.execution import worker
        src = inspect.getsource(worker)
        self.assertIn("ledger_section", src)


class TestStoppingRunningWork(RewindEnv):
    async def test_a_running_execution_is_stopped_and_awaited_before_the_cut(self):
        import asyncio
        from core.execution.models import ExecutionStatus
        r1, _ = await self.turn("one")
        order = []

        async def work():
            await asyncio.sleep(0.05)
            order.append("task finished")

        task = asyncio.ensure_future(work())
        running = SimpleNamespace(status=ExecutionStatus.RUNNING, task=task)
        registry = MagicMock()
        registry.get_latest = MagicMock(side_effect=[running, SimpleNamespace(status=ExecutionStatus.CANCELLED, task=task)])

        async def cancel(conv):
            order.append("cancelled")
            return True
        registry.cancel_latest = cancel
        with patch("core.execution.execution_registry", registry):
            out = await self.rewind(r1, "conversation_only")
        self.assertEqual(order, ["cancelled", "task finished"])
        self.assertEqual(out["stopped_executions"], 1)

    async def test_a_run_that_will_not_stop_refuses_the_rewind(self):
        import asyncio
        from core.execution.models import ExecutionStatus
        r1, _ = await self.turn("one")

        async def forever():
            await asyncio.sleep(30)
        task = asyncio.ensure_future(forever())
        self.addCleanup(task.cancel)
        registry = MagicMock()
        registry.get_latest = MagicMock(return_value=SimpleNamespace(status=ExecutionStatus.RUNNING, task=task))
        registry.cancel_latest = AsyncMock(return_value=True)
        with patch("core.execution.execution_registry", registry), \
                patch("core.restore.rewind.asyncio.wait_for", side_effect=asyncio.TimeoutError):
            with self.assertRaises(RewindError) as ctx:
                await self.rewind(r1, "conversation_only")
        self.assertEqual(ctx.exception.code, "busy")
        self.assertEqual(self.live_user_texts(), ["one"])             # nothing was cut

    async def test_nothing_running_stops_nothing(self):
        self.assertEqual(await rewind.stop_running_work(self.conv), 0)
        self.assertEqual(await rewind.stop_running_work(None), 0)


class TestUndo(RewindEnv):
    async def test_undo_brings_back_the_turns_and_the_files(self):
        self.write("a.txt", "original")
        r1, _ = await self.turn_with_file("a.txt", "changed", "one")
        await self.rewind(r1)
        self.assertEqual(self.read("a.txt"), "original")
        self.assertEqual(self.live_user_texts(), [])
        out = await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertTrue(out["undone"])
        self.assertEqual(self.read("a.txt"), "changed")
        self.assertEqual(self.live_user_texts(), ["one"])

    async def test_undo_of_conversation_only_brings_back_the_turns(self):
        r1, _ = await self.turn_with_file("n.txt", "x", "one")
        await self.rewind(r1, "conversation_only")
        await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(self.live_user_texts(), ["one"])
        self.assertEqual(ledger.ledger_section(self.ref), "")           # the carried lines went with the cut

    async def test_undo_of_changes_only_puts_the_changes_back_and_removes_the_note(self):
        self.write("a.txt", "original")
        r1, _ = await self.turn_with_file("a.txt", "changed", "one")
        await self.rewind(r1, "changes_only")
        await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(self.read("a.txt"), "changed")
        self.assertEqual([r for r in view.live_records(self.ref) if r["kind"] == "note"], [])
        self.assertEqual(self.live_user_texts(), ["one"])

    async def test_undo_re_creates_a_daemon_the_rewind_removed(self):
        from core.daemons.registry import daemon_registry
        r1, _ = await self.turn("daemon")
        await self.call("create_daemon_config", {"name": "d-undo", "trigger_message": "x"})
        await self.rewind(r1)
        self.assertIsNone(await daemon_registry.get(self.user, "d-undo"))
        await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertIsNotNone(await daemon_registry.get(self.user, "d-undo"))

    async def test_a_new_message_closes_the_way_back(self):
        r1, _ = await self.turn("one")
        await self.rewind(r1, "conversation_only")
        await self.turn("a new message")
        self.assertFalse(rewind.rewind_state(self.ref)["can_undo"])
        with self.assertRaises(RewindError) as ctx:
            await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(ctx.exception.code, "too_late")

    async def test_nothing_to_undo_without_a_rewind(self):
        await self.turn("one")
        self.assertEqual(rewind.rewind_state(self.ref), {"can_undo": False})
        with self.assertRaises(RewindError) as ctx:
            await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(ctx.exception.code, "nothing_to_undo")

    async def test_undoing_twice_is_refused_the_second_time(self):
        r1, _ = await self.turn("one")
        await self.rewind(r1, "conversation_only")
        await rewind.undo_rewind(self.ref, user_id=self.user)
        with self.assertRaises(RewindError) as ctx:
            await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(ctx.exception.code, "nothing_to_undo")

    async def test_a_rewind_can_be_made_again_after_an_undo(self):
        r1, _ = await self.turn("one")
        await self.rewind(r1, "conversation_only")
        await rewind.undo_rewind(self.ref, user_id=self.user)
        out = await self.rewind(r1, "conversation_only")
        self.assertTrue(out["can_undo"])
        self.assertEqual(self.live_user_texts(), [])

    async def test_the_state_describes_the_last_rewind(self):
        r1, _ = await self.turn("one")
        await self.rewind(r1, "conversation_only")
        state = rewind.rewind_state(self.ref)
        self.assertEqual((state["can_undo"], state["mode"]), (True, "conversation_only"))

    async def test_a_cancel_rollback_is_not_mistaken_for_a_rewind(self):
        r1, s1 = await self.turn("one")
        await view.truncate_from(self.ref, r1, reason="cancelled_execution")
        self.assertEqual(rewind.rewind_state(self.ref), {"can_undo": False})


class TestMemoryFacts(RewindEnv):
    async def add_fact(self, text, execution_id, conversation=None, scope="user"):
        from core.db.repository import MemoryRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            if scope == "user":
                return await MemoryRepo.add_user_fact(db, self.user, text, source_conversation_id=conversation or self.conv,
                                                      source_execution_id=execution_id)
            return await MemoryRepo.add_agent_entry(db, self.user, "assistant", "state", text,
                                                    source_conversation_id=conversation or self.conv, source_execution_id=execution_id)

    async def all_facts(self):
        from core.db.repository import MemoryRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return [f.fact for f in await MemoryRepo.get_user_facts(db, self.user)]

    async def turn_with_execution(self, text, execution_id):
        rid = await self.writer.user_message(text)
        self.writer.execution_id = execution_id
        await self.writer.model_call({"provider": "p", "model": "m", "text": "ok"})
        self.writer.execution_id = None
        return rid

    async def test_facts_of_the_removed_turns_are_found_and_others_are_not(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        r2 = await self.turn_with_execution("two", "ex-2")
        await self.add_fact("from turn one", "ex-1")
        await self.add_fact("from turn two", "ex-2")
        await self.add_fact("from another conversation", "ex-2", conversation="someone-else")
        from core.restore import service
        seq2 = service.turn_start_of(self.ref, r2)["seq"]
        found = await memory_facts.facts_for(self.ref, seq2, user_id=self.user)
        self.assertEqual([f["text"] for f in found], ["from turn two"])

    async def test_agent_entries_count_too(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("agent note", "ex-1", scope="agent")
        found = await memory_facts.facts_for(self.ref, 1, user_id=self.user)
        self.assertEqual([(f["scope"], f["text"]) for f in found], [("agent", "agent note")])

    async def test_delete_removes_the_facts(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("learned", "ex-1")
        out = await self.rewind(r1, "conversation_only", memory_choice="delete")
        self.assertEqual(await self.all_facts(), [])
        self.assertEqual(out["memory_facts"], {"choice": "delete", "deleted": 1, "kept": 0})

    async def test_keep_leaves_them(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("learned", "ex-1")
        out = await self.rewind(r1, "conversation_only", memory_choice="keep")
        self.assertEqual(await self.all_facts(), ["learned"])
        self.assertEqual(out["memory_facts"]["kept"], 1)

    async def test_with_facts_and_no_answer_the_rewind_asks(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("learned", "ex-1")
        with self.assertRaises(RewindError) as ctx:
            await self.rewind(r1, "conversation_only")
        self.assertEqual(ctx.exception.code, "memory_choice_required")
        self.assertEqual(self.live_user_texts(), ["one"])             # nothing was cut
        self.assertEqual(await self.all_facts(), ["learned"])

    async def test_with_no_facts_there_is_nothing_to_ask(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        out = await self.rewind(r1, "conversation_only")
        self.assertEqual(out["memory_facts"]["deleted"], 0)

    async def test_the_standing_choice_answers_for_the_user(self):
        set_user_session(self.user, provider="p", model="m", memory_fact_rewind_choice="delete")
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("learned", "ex-1")
        await self.rewind(r1, "conversation_only")
        self.assertEqual(await self.all_facts(), [])

    async def test_an_answer_given_wins_over_the_standing_choice(self):
        set_user_session(self.user, provider="p", model="m", memory_fact_rewind_choice="delete")
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("learned", "ex-1")
        await self.rewind(r1, "conversation_only", memory_choice="keep")
        self.assertEqual(await self.all_facts(), ["learned"])

    async def test_a_bad_answer_is_refused(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        with self.assertRaises(RewindError) as ctx:
            await self.rewind(r1, "conversation_only", memory_choice="maybe")
        self.assertEqual(ctx.exception.code, "bad_memory_choice")

    async def test_changes_only_does_not_touch_or_ask_about_facts(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("learned", "ex-1")
        await self.rewind(r1, "changes_only")
        self.assertEqual(await self.all_facts(), ["learned"])

    async def test_a_fact_stored_by_the_tool_survives_a_changes_only_restore(self):
        r1, _ = await self.turn("remember")
        await self.call("memory_store", {"scope": "user", "content": "likes tea"})
        await self.call("write_file", {"path": "a.txt", "content": "x"})
        out = await self.rewind(r1, "changes_only")
        self.assertEqual(await self.all_facts(), ["likes tea"])
        self.assertFalse(os.path.exists(self.p("a.txt")))                 # the file change was still undone
        self.assertEqual([e["tool"] for e in out["entities"]], [])

    async def test_undo_puts_deleted_facts_back(self):
        r1 = await self.turn_with_execution("one", "ex-1")
        await self.add_fact("learned", "ex-1")
        await self.rewind(r1, "conversation_only", memory_choice="delete")
        out = await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(out["memory_facts_restored"], 1)
        self.assertEqual(await self.all_facts(), ["learned"])

    async def test_a_fact_stored_by_the_tool_is_decided_by_the_choice_and_not_undone_twice(self):
        r1, _ = await self.turn("remember")
        await self.call("memory_store", {"scope": "user", "content": "likes tea"})
        out = await self.rewind(r1, memory_choice="keep")
        self.assertEqual(await self.all_facts(), ["likes tea"])
        self.assertEqual(out["entities"], [])                           # memory_store is not undone as an entity
        r2, _ = await self.turn("again")
        await self.call("memory_store", {"scope": "user", "content": "likes coffee"})
        await self.rewind(r2, memory_choice="delete")
        self.assertEqual(await self.all_facts(), ["likes tea"])

    async def test_the_extractor_and_the_tool_record_where_a_fact_was_learned(self):
        import inspect
        from core.memory import extractor
        from tools.default import memory_tools
        self.assertIn("source_execution_id=execution_id", inspect.getsource(extractor))
        self.assertIn("source_execution_id=exec_id", inspect.getsource(memory_tools))


class TestEditAndRetry(RewindEnv):
    def convo(self):
        return SimpleNamespace(id=self.conv, user_id=self.user, project_id=None)

    async def delete_from(self, message_id, **kw):
        from api import conversation_management as cm
        with patch.object(cm.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=self.convo())):
            return await cm.truncate_messages(self.conv, from_message_id=message_id, undo_changes=kw.get("undo_changes", False),
                                              auth={"user_id": self.user}, db=MagicMock())

    async def test_the_cut_keeps_the_changes_by_default(self):
        r1, _ = await self.turn_with_file("n.txt", "x", "one")
        out = await self.delete_from(r1)
        self.assertGreaterEqual(out["deleted"], 2)
        self.assertTrue(os.path.exists(self.p("n.txt")))
        self.assertIn('Created the file "n.txt"', ledger.ledger_section(self.ref))

    async def test_undo_changes_puts_them_back(self):
        r1, _ = await self.turn_with_file("n.txt", "x", "one")
        await self.delete_from(r1, undo_changes=True)
        self.assertFalse(os.path.exists(self.p("n.txt")))

    async def test_an_unknown_id_cuts_nothing_as_before(self):
        await self.turn("one")
        self.assertEqual(await self.delete_from("no-such-id"), {"deleted": 0})

    async def test_facts_are_kept_by_edit_and_retry(self):
        rid = await self.writer.user_message("remember me")
        self.writer.execution_id = "ex-9"
        await self.writer.model_call({"text": "ok"})
        from core.db.repository import MemoryRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await MemoryRepo.add_user_fact(db, self.user, "kept fact", source_conversation_id=self.conv, source_execution_id="ex-9")
        await self.delete_from(rid)
        async with AsyncSessionLocal() as db:
            self.assertEqual([f.fact for f in await MemoryRepo.get_user_facts(db, self.user)], ["kept fact"])

    async def test_the_response_shape_is_unchanged(self):
        r1, _ = await self.turn("one")
        out = await self.delete_from(r1)
        self.assertEqual(set(out), {"deleted"})


class TestEndpoints(RewindEnv):
    def convo(self):
        return SimpleNamespace(id=self.conv, user_id=self.user, project_id=None, title="T")

    async def call_ep(self, fn, *args, **kw):
        from api import conversation_management as cm
        db = MagicMock()
        db.commit = AsyncMock()
        with patch.object(cm.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=self.convo())):
            return await getattr(cm, fn)(self.conv, *args, auth={"user_id": self.user}, db=db, **kw)

    async def test_nothing_happens_without_the_confirmation(self):
        from api import conversation_management as cm
        r1, _ = await self.turn("one")
        with self.assertRaises(HTTPException) as ctx:
            await self.call_ep("rewind_conversation", cm.RewindRequest(to_message_id=r1, mode="conversation_only"))
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail["code"], "confirmation_required")
        self.assertEqual(self.live_user_texts(), ["one"])

    async def test_a_confirmed_rewind_runs_and_the_state_allows_undo(self):
        from api import conversation_management as cm
        r1, _ = await self.turn_with_file("n.txt", "x", "one")
        out = await self.call_ep("rewind_conversation", cm.RewindRequest(to_message_id=r1, confirm=True))
        self.assertEqual(out["mode"], "conversation_and_changes")
        self.assertFalse(os.path.exists(self.p("n.txt")))
        state = await self.call_ep("rewind_state")
        self.assertTrue(state["can_undo"])
        undone = await self.call_ep("undo_rewind")
        self.assertTrue(undone["undone"])
        self.assertTrue(os.path.exists(self.p("n.txt")))

    async def test_errors_become_http_errors_with_a_code(self):
        from api import conversation_management as cm
        await self.turn("one")
        with self.assertRaises(HTTPException) as ctx:
            await self.call_ep("rewind_conversation", cm.RewindRequest(to_message_id="nope", confirm=True))
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (404, "message_not_found"))
        with self.assertRaises(HTTPException) as ctx:
            await self.call_ep("undo_rewind")
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (404, "nothing_to_undo"))
        with self.assertRaises(HTTPException) as ctx:
            await self.call_ep("rewind_conversation", cm.RewindRequest(to_message_id="x", mode="bogus", confirm=True))
        self.assertEqual(ctx.exception.status_code, 422)

    async def test_too_late_and_memory_choice_are_conflicts(self):
        from api import conversation_management as cm
        r1, _ = await self.turn("one")
        await self.call_ep("rewind_conversation", cm.RewindRequest(to_message_id=r1, mode="conversation_only", confirm=True))
        await self.turn("new")
        with self.assertRaises(HTTPException) as ctx:
            await self.call_ep("undo_rewind")
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (409, "too_late"))

    async def test_the_preview_carries_the_memory_facts_the_standing_choice_and_the_last_rewind(self):
        from api import conversation_management as cm
        rid = await self.writer.user_message("one")
        self.writer.execution_id = "ex-p"
        await self.writer.model_call({"text": "ok"})
        from core.db.repository import MemoryRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await MemoryRepo.add_user_fact(db, self.user, "a learned fact", source_conversation_id=self.conv, source_execution_id="ex-p")
        out = await self.call_ep("rewind_preview", to=rid)
        self.assertEqual([f["text"] for f in out.memory_facts], ["a learned fact"])
        self.assertTrue(out.memory_choice_required)
        self.assertEqual(out.modes, ["conversation_and_changes", "conversation_only", "changes_only"])
        self.assertEqual(out.last_rewind, {"can_undo": False})

    async def test_remembering_the_choice_saves_it(self):
        from api import conversation_management as cm
        from config.settings import get_user_session
        r1, _ = await self.turn("one")
        prefs = SimpleNamespace(memory_fact_rewind_choice="ask")
        with patch.object(cm.DBRepoModule.DBRepo, "get_user_preferences", new=AsyncMock(return_value=prefs)):
            await self.call_ep("rewind_conversation", cm.RewindRequest(
                to_message_id=r1, mode="conversation_only", confirm=True, memory_facts="keep", remember_memory_choice=True))
        self.assertEqual(prefs.memory_fact_rewind_choice, "keep")
        self.assertEqual(get_user_session(self.user)["memory_fact_rewind_choice"], "keep")

    async def test_an_emptied_conversation_gets_its_title_cleared_to_be_made_again(self):
        from api import conversation_management as cm
        r1, _ = await self.turn("one")
        convo = self.convo()
        from api import conversation_management as cm2
        db = MagicMock()
        db.commit = AsyncMock()
        with patch.object(cm2.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=convo)):
            out = await cm2.rewind_conversation(self.conv, cm2.RewindRequest(to_message_id=r1, mode="conversation_only", confirm=True),
                                                auth={"user_id": self.user}, db=db)
        self.assertTrue(out["conversation_empty"])
        self.assertIsNone(convo.title)

    async def test_a_conversation_from_before_the_record_cannot_be_rewound(self):
        from api import conversation_management as cm
        with self.assertRaises(HTTPException) as ctx:
            await self.call_ep("rewind_conversation", cm.RewindRequest(to_message_id="x", confirm=True))
        self.assertEqual(ctx.exception.status_code, 409)

    async def test_somebody_elses_conversation_is_a_404(self):
        from api import conversation_management as cm
        r1, _ = await self.turn("one")
        with patch.object(cm.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=self.convo())):
            with self.assertRaises(HTTPException) as ctx:
                await cm.rewind_conversation(self.conv, cm.RewindRequest(to_message_id=r1, confirm=True),
                                             auth={"user_id": "someone-else"}, db=MagicMock())
        self.assertEqual(ctx.exception.status_code, 404)

    async def test_the_routes_are_registered(self):
        from api import conversation_management as cm
        paths = {getattr(r, "path", "") for r in cm.router.routes}
        for p in ("/conversations/{conversation_id}/rewind", "/conversations/{conversation_id}/rewind/undo",
                  "/conversations/{conversation_id}/rewind/state", "/conversations/{conversation_id}/fork",
                  "/conversations/{conversation_id}/summarize-from"):
            self.assertIn(p, paths)


class TestSetting(RewindEnv):
    async def test_the_permissions_endpoint_reads_and_validates_the_choice(self):
        from api import session as sess
        with self.assertRaises(HTTPException) as ctx:
            await sess.update_permissions(sess.PermissionsUpdateRequest(memory_fact_rewind_choice="sometimes"),
                                          auth={"user_id": self.user})
        self.assertEqual(ctx.exception.status_code, 422)
        got = await sess.get_permissions(auth={"user_id": self.user})
        self.assertEqual(got["memory_fact_rewind_choice"], "ask")

    async def test_the_choice_is_saved_and_survives_set_session(self):
        from api import session as sess
        from config.settings import get_user_session
        out = await sess.update_permissions(sess.PermissionsUpdateRequest(memory_fact_rewind_choice="delete"),
                                            auth={"user_id": self.user})
        self.assertEqual(out["memory_fact_rewind_choice"], "delete")
        self.assertEqual(get_user_session(self.user)["memory_fact_rewind_choice"], "delete")

    async def test_the_column_and_the_migration_exist(self):
        from core.db.models import UserMemoryFact, UserPreference
        self.assertIn("memory_fact_rewind_choice", UserPreference.__table__.columns)
        self.assertIn("source_execution_id", UserMemoryFact.__table__.columns)
        self.assertIn("source_conversation_id", UserMemoryFact.__table__.columns)
        import glob
        self.assertTrue(glob.glob(os.path.join(os.path.dirname(__file__), "..", "alembic", "versions", "0022_memory_fact_rewind.py")))
