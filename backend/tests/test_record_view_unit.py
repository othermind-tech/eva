# tests/test_record_view_unit.py
"""
TR-07 phase 2: the read side of the record (core/record/view.py) and the storage interface (core/record/backend.py).

  * live records: a revert supersedes, a later revert undoes it, a compaction is judged by what it covers
  * messages: how a record becomes the rows the API and the UI see (and which records are not messages at all)
  * list / get: cursor paging by message id, a message from a multi-call tool round, a superseded message is gone
  * truncate: the one primitive behind retry, edit and rewind (whole turns, the exact cut for a cancelled run)

Run with:
    pytest tests/test_record_view_unit.py -v
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from core.record import view
from core.record.backend import FileBackend, StreamRef, get_backend, set_backend
from core.record.recorder import RecordWriter


def _call(call_id="c1", name="read_file", args=None):
    return SimpleNamespace(call_id=call_id, tool_name=name, arguments=args or {"path": "a.txt"})


async def _turn(w: RecordWriter, text="hi", answer="hello", tools=()):
    """One whole turn: the user's message, optional tool rounds [(name, args, result)], the final answer. Returns ids."""
    ids = {"user": await w.user_message(text), "calls": [], "results": []}
    for i, (name, args, result) in enumerate(tools):
        tc = _call(f"call-{i}-{ids['user'][:4]}", name, args)
        ids["calls"].append(await w.model_call({"provider": "p", "model": "m", "text": f"narration {i}", "reasoning": f"thought {i}",
                                                 "tool_calls": [{"id": tc.call_id, "name": name, "arguments": args}]}))
        ids["results"] += await w.tool_results([tc], [(tc, result)])
    ids["answer"] = await w.model_call({"provider": "p", "model": "m", "text": answer})
    return ids


def _ref(conv="c1"):
    return StreamRef.conversation("u1", conv)


class TestLiveRecords(unittest.IsolatedAsyncioTestCase):
    async def test_a_revert_supersedes_the_range_and_is_itself_never_shown(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "one", "answer one")
        b = await _turn(w, "two", "answer two")
        await view.truncate_from(_ref(), b["user"])
        live = view.live_records(_ref())
        self.assertEqual([r["id"] for r in live], [a["user"], a["answer"]])
        self.assertNotIn("revert", [r["kind"] for r in live])

    async def test_records_written_after_a_revert_are_live(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "one", "a1")
        b = await _turn(w, "two", "a2")
        await view.truncate_from(_ref(), b["user"])
        c = await _turn(w, "two again", "a2b")
        self.assertEqual([r["id"] for r in view.live_records(_ref())], [a["user"], a["answer"], c["user"], c["answer"]])

    async def test_a_later_revert_undoes_an_earlier_one(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "one", "a1")
        b = await _turn(w, "two", "a2")
        await view.truncate_from(_ref(), b["user"])
        first_revert = [r for r in w.records() if r["kind"] == "revert"][0]
        # undo: supersede the revert record itself
        await w.revert(from_seq=first_revert["seq"], to_seq=first_revert["seq"], reason="undo")
        self.assertEqual([r["id"] for r in view.live_records(_ref())],
                         [a["user"], a["answer"], b["user"], b["answer"]])

    async def test_a_compaction_that_covers_only_what_is_kept_survives_the_cut(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "one", "a1")
        b = await _turn(w, "two", "a2")
        last_a = w.records()[1]["seq"]                                   # the end of turn one
        comp = await w.compaction(summary_text="turn one in short", covers_from_seq=1, covers_to_seq=last_a)
        await view.truncate_from(_ref(), b["user"])                       # cuts turn two, which the summary does not cover
        self.assertIn(comp, [r["id"] for r in view.live_records(_ref())])

    async def test_a_compaction_that_covers_anything_removed_goes_with_it(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "one", "a1")
        b = await _turn(w, "two", "a2")
        end_b = w.records()[-1]["seq"]
        comp = await w.compaction(summary_text="both turns", covers_from_seq=1, covers_to_seq=end_b)
        await view.truncate_from(_ref(), b["user"])
        self.assertNotIn(comp, [r["id"] for r in view.live_records(_ref())])

    async def test_last_seq_counts_every_record_including_reverts(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _turn(w)
        before = view.last_seq(_ref())
        await view.truncate_from(_ref(), w.records()[0]["id"])
        self.assertEqual(view.last_seq(_ref()), before + 1)
        self.assertEqual(view.last_seq(_ref("nothing-here")), 0)


class TestMessages(unittest.IsolatedAsyncioTestCase):
    async def test_a_plain_turn_is_two_messages(self):
        w = RecordWriter.for_conversation("u1", "c1")
        ids = await _turn(w, "question", "the answer")
        rows = view.all_messages(_ref())
        self.assertEqual([(r.id, r.role, r.type, r.content) for r in rows],
                         [(ids["user"], "user", None, "question"), (ids["answer"], "assistant", "text", "the answer")])
        self.assertEqual([r.turn for r in rows], [1, 1])

    async def test_a_tool_round_is_a_tool_call_row_and_a_tool_result_row(self):
        w = RecordWriter.for_conversation("u1", "c1")
        ids = await _turn(w, "q", "done", tools=[("read_file", {"path": "a"}, {"ok": True, "result": {"content": "x"}})])
        rows = view.all_messages(_ref())
        self.assertEqual([r.role for r in rows], ["user", "assistant", "tool", "assistant"])
        call, result = rows[1], rows[2]
        self.assertEqual((call.type, call.tool_name, call.tool_args, call.content, call.reasoning),
                         ("tool_call", "read_file", {"path": "a"}, "narration 0", "thought 0"))
        self.assertEqual((result.type, result.tool_name, result.tool_result), ("tool_result", "read_file", {"ok": True, "result": {"content": "x"}}))
        self.assertEqual(call.tool_call_id, result.tool_call_id)
        self.assertEqual((call.id, result.id), (ids["calls"][0], ids["results"][0]))

    async def test_a_round_with_several_calls_is_one_row_per_call_each_addressable(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        mc = await w.model_call({"text": "doing two things", "tool_calls": [
            {"id": "a", "name": "read_file", "arguments": {"path": "1"}}, {"id": "b", "name": "web_search", "arguments": {"q": "x"}}]})
        rows = view.all_messages(_ref())
        calls = [r for r in rows if r.type == "tool_call"]
        self.assertEqual([r.id for r in calls], [mc, f"{mc}#1"])
        self.assertEqual([r.tool_name for r in calls], ["read_file", "web_search"])
        self.assertEqual([r.content for r in calls], ["doing two things", None], "the narration is on the first row only")
        self.assertEqual(view.get_message(_ref(), f"{mc}#1").tool_name, "web_search")
        self.assertEqual(view.record_id_of(f"{mc}#1"), mc)

    async def test_what_is_not_a_conversation_message_is_not_listed(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _turn(w)
        await w.background_call(purpose="title_generator", provider="p", model="m", text="A title")
        await w.event("gate", {"gate": "tool_approval"})
        await w.event("plan", {"event": "proposed"})
        await w.compaction(summary_text="s", covers_from_seq=1, covers_to_seq=2)
        self.assertEqual([r.role for r in view.all_messages(_ref())], ["user", "assistant"])

    async def test_an_empty_answer_shows_the_placeholder_and_the_forced_answer_is_a_message(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("hi")
        empty = await w.model_call({"text": ""})
        forced = await w.model_call({"text": "best effort", "purpose": "forced_answer"})
        rows = view.all_messages(_ref())
        self.assertEqual([r.content for r in rows[1:]], [view.PLACEHOLDER_EMPTY_ANSWER, "best effort"])
        self.assertEqual([r.id for r in rows[1:]], [empty, forced])

    async def test_added_context_is_a_user_message_of_its_own_type_and_wakeup_is_a_plain_user_message(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("hi")
        ctx = await w.user_message("[attached notes]", subtype="attachment_context")
        wake = await w.user_message("[Scheduled wakeup fired]", subtype="wakeup")
        rows = {r.id: r for r in view.all_messages(_ref())}
        self.assertEqual((rows[ctx].role, rows[ctx].type), ("user", "attachment_context"))
        self.assertEqual((rows[wake].role, rows[wake].type), ("user", None))
        self.assertEqual([rows[ctx].turn, rows[wake].turn], [1, 2], "added context is not a turn, a wakeup is")

    async def test_the_message_response_schema_accepts_a_row(self):
        from api.schemas.responses import MessageResponse
        w = RecordWriter.for_conversation("u1", "c1")
        await _turn(w, tools=[("shell", {"cmd": "x"}, {"ok": False, "error": "boom"})])
        shaped = [MessageResponse.model_validate(r) for r in view.all_messages(_ref())]
        self.assertTrue(shaped[2].is_error)
        self.assertEqual(shaped[2].tool_call_id, shaped[1].tool_call_id)


class TestListAndGet(unittest.IsolatedAsyncioTestCase):
    async def _conversation(self, turns):
        w = RecordWriter.for_conversation("u1", "c1")
        out = []
        for i in range(turns):
            out.append(await _turn(w, f"q{i}", f"a{i}"))
        return w, out

    async def test_the_newest_page_comes_oldest_first_with_a_cursor(self):
        _, ids = await self._conversation(5)                              # 10 messages
        rows, has_more, cursor = view.list_messages(_ref(), limit=4)
        self.assertEqual([r.content for r in rows], ["q3", "a3", "q4", "a4"])
        self.assertTrue(has_more)
        self.assertEqual(cursor, rows[0].id)

    async def test_the_cursor_pages_back_without_overlap_or_gaps(self):
        _, ids = await self._conversation(5)
        seen, cursor = [], None
        for _ in range(10):
            rows, has_more, cursor = view.list_messages(_ref(), limit=3, before_id=cursor)
            seen = [r.content for r in rows] + seen
            if not has_more:
                break
        self.assertEqual(seen, [c for i in range(5) for c in (f"q{i}", f"a{i}")])

    async def test_a_small_conversation_has_no_more_and_no_cursor(self):
        await self._conversation(1)
        rows, has_more, cursor = view.list_messages(_ref(), limit=100)
        self.assertEqual((len(rows), has_more, cursor), (2, False, None))

    async def test_the_limit_is_clamped(self):
        await self._conversation(1)
        rows, _, _ = view.list_messages(_ref(), limit=10_000)
        self.assertEqual(len(rows), 2)
        rows, _, _ = view.list_messages(_ref(), limit=0)
        self.assertEqual(len(rows), 1)

    async def test_paging_honours_a_revert(self):
        w, ids = await self._conversation(4)
        await view.truncate_from(_ref(), ids[2]["user"])
        rows, has_more, _ = view.list_messages(_ref(), limit=100)
        self.assertEqual([r.content for r in rows], ["q0", "a0", "q1", "a1"])

    async def test_a_cursor_inside_a_multi_call_round_keeps_the_earlier_rows_of_that_round(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        mc = await w.model_call({"text": "x", "tool_calls": [
            {"id": "a", "name": "t1", "arguments": {}}, {"id": "b", "name": "t2", "arguments": {}}, {"id": "c", "name": "t3", "arguments": {}}]})
        rows, _, _ = view.list_messages(_ref(), limit=100, before_id=f"{mc}#2")
        self.assertEqual([r.id for r in rows], [rows[0].id, mc, f"{mc}#1"])

    async def test_get_message_finds_live_messages_only(self):
        w, ids = await self._conversation(2)
        self.assertEqual(view.get_message(_ref(), ids[1]["answer"]).content, "a1")
        await view.truncate_from(_ref(), ids[1]["user"])
        self.assertIsNone(view.get_message(_ref(), ids[1]["answer"]))
        self.assertIsNone(view.get_message(_ref(), "not-an-id"))
        self.assertEqual(view.get_message(_ref(), ids[0]["user"]).content, "q0")

    async def test_a_background_call_is_not_a_message(self):
        w, _ = await self._conversation(1)
        bg = await w.background_call(purpose="x", provider="p", model="m", text="t")
        self.assertIsNone(view.get_message(_ref(), bg))


class TestTruncate(unittest.IsolatedAsyncioTestCase):
    async def test_cutting_at_a_user_message_removes_it_and_everything_after(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "q0", "a0")
        b = await _turn(w, "q1", "a1", tools=[("read_file", {}, {"ok": True})])
        removed = await view.truncate_from(_ref(), b["user"])
        self.assertEqual(removed, 4)                                     # user, tool call, tool result, answer
        self.assertEqual([r.content for r in view.all_messages(_ref())], ["q0", "a0"])

    async def test_an_id_that_is_not_a_user_message_snaps_to_the_start_of_its_turn(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "q0", "a0")
        b = await _turn(w, "q1", "a1", tools=[("read_file", {}, {"ok": True})])
        removed = await view.truncate_from(_ref(), b["results"][0])        # a tool result in the middle of turn two
        self.assertEqual(removed, 4)
        self.assertEqual([r.content for r in view.all_messages(_ref())], ["q0", "a0"], "no orphaned tool rows are left behind")

    async def test_the_exact_cut_for_a_cancelled_run_keeps_the_users_message(self):
        w = RecordWriter.for_conversation("u1", "c1")
        user = await w.user_message("do it")
        first_tool_round = await w.model_call({"text": "", "tool_calls": [{"id": "c", "name": "shell", "arguments": {}}]})
        tc = _call("c", "shell", {})
        await w.tool_results([tc], [(tc, {"ok": True})])
        removed = await view.truncate_from(_ref(), first_tool_round, whole_turn=False, reason="cancelled_execution")
        self.assertEqual(removed, 2)
        self.assertEqual([r.id for r in view.all_messages(_ref())], [user])

    async def test_the_exact_cut_accepts_any_live_record_but_the_api_cut_only_a_message(self):
        w = RecordWriter.for_conversation("u1", "c1")
        user = await w.user_message("do it")
        plan = await w.event("plan", {"event": "executing", "goal": "g", "steps": []})
        await w.model_call({"text": "work"})
        self.assertEqual(await view.truncate_from(_ref(), plan), 0, "a plan is not a message: the API cut finds nothing")
        self.assertEqual(await view.truncate_from(_ref(), plan, whole_turn=False, reason="cancelled_execution"), 1)
        self.assertEqual([r.id for r in view.all_messages(_ref())], [user])
        self.assertIsNone(view.get_live_record(_ref(), plan), "the plan is superseded now")

    async def test_get_live_record_finds_records_that_are_not_messages_and_never_a_revert(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("x")
        gate = await w.event("gate", {"gate": "tool_approval"})
        self.assertEqual(view.get_live_record(_ref(), gate)["kind"], "gate")
        self.assertIsNone(view.get_message(_ref(), gate), "but it is not a message")
        rev = await w.revert(from_seq=1, to_seq=1, reason="x")
        self.assertIsNone(view.get_live_record(_ref(), rev))

    async def test_an_unknown_or_already_removed_id_removes_nothing_and_writes_nothing(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "q0", "a0")
        await view.truncate_from(_ref(), a["user"])
        count = len(w.records())
        self.assertEqual(await view.truncate_from(_ref(), a["user"]), 0)
        self.assertEqual(await view.truncate_from(_ref(), "nope"), 0)
        self.assertEqual(len(w.records()), count)

    async def test_the_revert_names_what_it_supersedes_and_why(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "q0", "a0")
        await view.truncate_from(_ref(), a["user"], reason="edit")
        revert = [r for r in w.records() if r["kind"] == "revert"][0]
        self.assertEqual(revert["canon"]["supersedes"], [1, 2])
        self.assertEqual((revert["canon"]["reason"], revert["canon"]["from_record_id"]), ("edit", a["user"]))

    async def test_edit_replaces_a_message_in_the_middle(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "q0", "a0")
        b = await _turn(w, "q1", "a1")
        c = await _turn(w, "q2", "a2")
        await view.truncate_from(_ref(), b["user"])
        await _turn(w, "q1 edited", "a1 edited")
        self.assertEqual([r.content for r in view.all_messages(_ref())], ["q0", "a0", "q1 edited", "a1 edited"])

    async def test_the_old_records_stay_on_disk_for_audit(self):
        w = RecordWriter.for_conversation("u1", "c1")
        a = await _turn(w, "q0", "a0")
        await view.truncate_from(_ref(), a["user"])
        self.assertEqual([r["kind"] for r in w.records()], ["user", "model_call", "revert"])


class TestConversationMessages(unittest.IsolatedAsyncioTestCase):
    async def test_the_words_only_helper_leaves_out_tool_rows(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _turn(w, "q", "a", tools=[("read_file", {}, {"ok": True})])
        self.assertEqual([r.role for r in view.conversation_messages(_ref())], ["user", "assistant"])
        self.assertEqual(len(view.conversation_messages(_ref(), include_tools=True)), 4)


class TestStorageInterface(unittest.IsolatedAsyncioTestCase):
    async def test_the_view_and_the_writer_only_use_the_backend_they_are_given(self):
        calls = []

        class Spy(FileBackend):
            def append(self, ref, records, *, meta=None, sync=False):
                calls.append(("append", ref.kind, len(records), sync))
                return super().append(ref, records, meta=meta, sync=sync)

            def iter_records_backward(self, ref, *, resolve=False):
                calls.append(("backward", ref.kind))
                return super().iter_records_backward(ref, resolve=resolve)

        previous = set_backend(Spy())
        try:
            w = RecordWriter.for_conversation("u1", "c1")
            await _turn(w)
            view.all_messages(_ref())
        finally:
            set_backend(previous)
        self.assertIn(("append", "conversation", 1, True), calls, "the user message and the last answer are synced")
        self.assertTrue(any(c[0] == "backward" for c in calls))

    async def test_the_last_call_of_a_turn_is_synced_a_tool_round_is_not(self):
        syncs = []

        class Spy(FileBackend):
            def append(self, ref, records, *, meta=None, sync=False):
                syncs.append((records[0]["kind"], bool((records[0].get("canon") or {}).get("tool_calls")), sync))
                return super().append(ref, records, meta=meta, sync=sync)

        previous = set_backend(Spy())
        try:
            w = RecordWriter.for_conversation("u1", "c1")
            await _turn(w, tools=[("read_file", {}, {"ok": True})])
        finally:
            set_backend(previous)
        self.assertIn(("user", False, True), syncs)
        self.assertIn(("model_call", True, False), syncs)
        self.assertIn(("model_call", False, True), syncs)

    async def test_a_compaction_and_a_revert_are_synced_to_disk(self):
        syncs = {}

        class Spy(FileBackend):
            def append(self, ref, records, *, meta=None, sync=False):
                syncs[records[0]["kind"]] = sync
                return super().append(ref, records, meta=meta, sync=sync)

        previous = set_backend(Spy())
        try:
            w = RecordWriter.for_conversation("u1", "c1")
            ids = await _turn(w)
            await w.compaction(summary_text="s", covers_from_seq=1, covers_to_seq=2)
            await view.truncate_from(_ref(), ids["user"])
            await w.event("gate", {"gate": "tool_approval"})
        finally:
            set_backend(previous)
        self.assertTrue(syncs["compaction"])
        self.assertTrue(syncs["revert"])
        self.assertFalse(syncs["gate"], "an audit record does not pay for a sync")

    async def test_find_and_seq_of_see_records_written_after_the_index_was_built(self):
        w = RecordWriter.for_conversation("u1", "c1")
        first = await w.user_message("one")
        backend = get_backend()
        self.assertEqual(backend.seq_of(_ref(), first), 1)
        second = await w.user_message("two")
        self.assertEqual(backend.seq_of(_ref(), second), 2)
        self.assertEqual(backend.find(_ref(), second)["canon"]["content"], "two")
        self.assertIsNone(backend.find(_ref(), "missing"))

    async def test_aux_text_is_kept_beside_the_stream_and_is_not_a_record(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("one")
        backend = get_backend()
        self.assertIsNone(backend.read_aux(_ref(), "summary.md"))
        backend.write_aux(_ref(), "summary.md", "hello")
        self.assertEqual(backend.read_aux(_ref(), "summary.md"), "hello")
        self.assertEqual(len(w.records()), 1)

    async def test_exists_move_and_delete(self):
        w = RecordWriter.for_conversation("u1", "c1")
        backend = get_backend()
        self.assertFalse(backend.exists(_ref()))
        await w.user_message("one")
        self.assertTrue(backend.exists(_ref()))
        self.assertTrue(backend.move_conversation("u1", "c1", "p1"))
        self.assertEqual([r["canon"]["content"] for r in backend.iter_records(StreamRef.conversation("u1", "c1", "p1"))], ["one"])
        self.assertTrue(backend.delete_conversation("u1", "c1"))
        self.assertFalse(backend.exists(_ref()))

    async def test_a_base_backend_refuses_everything_so_a_new_one_must_implement_it_all(self):
        from core.record.backend import RecordBackend
        base = RecordBackend()
        with self.assertRaises(NotImplementedError):
            base.append(_ref(), [])
        with self.assertRaises(NotImplementedError):
            list(base.iter_records(_ref()))


if __name__ == "__main__":
    unittest.main()
