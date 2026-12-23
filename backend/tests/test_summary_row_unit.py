# tests/test_summary_row_unit.py
"""
TR-08: the `summary` row of "Summarize from here". Without it a reload shows the whole conversation while the model reads a
summary; the row says where the summary begins.

  * the row    type "summary"; the text, the message it starts at, how many messages it covers, the time
  * placement  in GET /messages at the point the summary starts, in order with the other rows, also across pages
  * rules      rewind, undo, edit and retry and fork treat it like any other row; a second summary has its own row
  * the call   POST .../summarize-from returns the row (and its id) to show without a reload

Run with:
    pytest tests/test_summary_row_unit.py -v
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from api.schemas.responses import MessageResponse, PaginatedMessagesResponse
from core.record import fork, summarize_from, view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter
from core.restore import rewind
from tests.test_rewind_unit import RewindEnv

SESSION = {"provider": "p", "model": "m", "api_key": "k", "fallback_chain": []}


class SummaryEnv(RewindEnv):
    async def turns(self, n):
        ids = []
        for i in range(n):
            rid, _ = await self.turn(f"q{i}")
            await self.answer(f"a{i}")
            ids.append(rid)
        return ids

    async def summarize(self, message, text="a short summary"):
        with patch("core.memory.summarizer.summarise", new=AsyncMock(return_value=text)):
            return await summarize_from.summarize_from(self.ref, user_id=self.user, from_message_id=message, session=SESSION)

    def rows(self):
        return view.all_messages(self.ref, with_notices=True)

    def kinds(self, rows=None):
        return [(r.type or r.role) for r in (rows if rows is not None else self.rows())]


class TestTheRow(SummaryEnv):
    async def test_the_row_has_the_text_the_start_the_count_and_the_time(self):
        r = await self.turns(3)
        out = await self.summarize(r[1])
        row = [x for x in self.rows() if x.type == "summary"][0]
        self.assertEqual((row.role, row.content, row.id), ("assistant", "a short summary", out["row_id"]))
        d = row.detail
        self.assertEqual(d["summary"], "a short summary")
        self.assertEqual(d["from_message_id"], r[1])
        self.assertEqual(d["messages_covered"], 4)                      # two turns: question and answer each
        self.assertLess(d["covers_from_seq"], d["covers_to_seq"])
        self.assertIsNotNone(row.created_at)

    async def test_it_comes_back_where_the_summary_starts_in_order_with_the_other_rows(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        self.assertEqual(self.kinds(), ["user", "text", "summary", "user", "text", "user", "text"])

    async def test_the_list_endpoint_shape_has_the_row(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        rows, has_more, cursor = view.list_messages(self.ref, limit=100)
        page = PaginatedMessagesResponse(messages=rows, has_more=has_more, next_cursor=cursor)
        types = [m.type for m in page.messages]
        self.assertEqual(types.count("summary"), 1)
        self.assertEqual(page.messages[types.index("summary")].detail["from_message_id"], r[1])

    async def test_the_list_and_the_full_read_agree(self):
        r = await self.turns(4)
        await self.summarize(r[2])
        listed, _more, _cur = view.list_messages(self.ref, limit=100)
        self.assertEqual([x.id for x in listed], [x.id for x in self.rows()])

    async def test_the_readers_that_want_the_conversations_words_never_get_it(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        self.assertNotIn("summary", self.kinds(view.all_messages(self.ref)))
        self.assertNotIn("summary", [(x.type or x.role) for x in view.conversation_messages(self.ref)])

    async def test_a_row_as_the_api_returns_it(self):
        r = await self.turns(2)
        await self.summarize(r[1])
        row = [x for x in self.rows() if x.type == "summary"][0]
        resp = MessageResponse.model_validate(row)
        self.assertEqual((resp.type, resp.content, resp.detail["from_message_id"]), ("summary", "a short summary", r[1]))

    async def test_no_summary_no_row(self):
        await self.turns(2)
        self.assertNotIn("summary", self.kinds())


class TestPaging(SummaryEnv):
    async def test_pages_that_cut_at_the_row_lose_and_repeat_nothing(self):
        r = await self.turns(4)
        await self.summarize(r[1])
        everything = [x.id for x in self.rows()]
        for limit in (1, 2, 3, 4, 5):
            seen, cursor = [], None
            for _ in range(40):
                rows, more, cursor = view.list_messages(self.ref, limit=limit, before_id=cursor)
                seen = [x.id for x in rows] + seen
                if not more:
                    break
            self.assertEqual(seen, everything, f"limit {limit}")

    async def test_the_row_can_be_the_first_row_of_a_page_and_a_cursor(self):
        r = await self.turns(3)
        out = await self.summarize(r[1])
        everything = [x.id for x in self.rows()]
        idx = everything.index(out["row_id"])
        rows, more, cursor = view.list_messages(self.ref, limit=len(everything) - idx)
        self.assertEqual(rows[0].id, out["row_id"])
        self.assertTrue(more)
        self.assertEqual(cursor, out["row_id"])
        older, _m, _c = view.list_messages(self.ref, limit=100, before_id=out["row_id"])
        self.assertEqual([x.id for x in older], everything[:idx])


class TestSameRulesAsOtherRows(SummaryEnv):
    async def test_a_rewind_to_before_the_row_removes_it_and_undo_brings_it_back(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r[1], mode="conversation_only")
        self.assertNotIn("summary", self.kinds())
        await rewind.undo_rewind(self.ref, user_id=self.user)
        self.assertEqual(self.kinds().count("summary"), 1)

    async def test_a_rewind_to_a_turn_after_the_row_keeps_it(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        r4, _ = await self.turn("q-after")
        await self.answer("a-after")
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r4, mode="conversation_only")
        self.assertEqual(self.kinds().count("summary"), 1)

    async def test_a_rewind_to_a_turn_inside_the_summarised_range_removes_it(self):
        r = await self.turns(4)
        await self.summarize(r[1])
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=r[2], mode="conversation_only")
        self.assertNotIn("summary", self.kinds())

    async def test_edit_or_retry_of_a_message_before_the_row_removes_it(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        await view.truncate_from(self.ref, r[0])
        self.assertNotIn("summary", self.kinds())

    async def test_edit_or_retry_of_a_message_after_the_row_keeps_it(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        r4, _ = await self.turn("q-after")
        await view.truncate_from(self.ref, r4)
        self.assertEqual(self.kinds().count("summary"), 1)

    async def test_a_fork_that_includes_the_summary_keeps_the_row_and_one_that_stops_before_it_does_not(self):
        r = await self.turns(3)
        await self.summarize(r[1])
        r4, _ = await self.turn("q-after")
        await self.answer("a-after")
        point = fork.fork_point(self.ref, r4, True)
        fork.copy_record(self.ref, self.user, "fork-with", None, point["cut_seq"], {})
        with_row = view.all_messages(StreamRef.conversation(self.user, "fork-with"), with_notices=True)
        self.assertEqual([x.type for x in with_row].count("summary"), 1)
        point = fork.fork_point(self.ref, r[1], True)
        fork.copy_record(self.ref, self.user, "fork-without", None, point["cut_seq"], {})
        without = view.all_messages(StreamRef.conversation(self.user, "fork-without"), with_notices=True)
        self.assertNotIn("summary", [x.type for x in without])


class TestMoreThanOne(SummaryEnv):
    async def test_a_later_summary_has_its_own_row(self):
        r = await self.turns(5)
        await self.summarize(r[1], "first")
        r6, _ = await self.turn("q-after")
        await self.answer("a-after")
        r7, _ = await self.turn("q-later")
        await self.answer("a-later")
        await self.summarize(r7, "second")
        rows = [x for x in self.rows() if x.type == "summary"]
        self.assertEqual([x.content for x in rows], ["first", "second"])
        ids = [x.id for x in self.rows()]
        self.assertLess(ids.index(rows[0].id), ids.index(rows[1].id))

    async def test_a_second_summary_from_the_same_point_replaces_the_first_row(self):
        r = await self.turns(3)
        await self.summarize(r[1], "first")
        await self.summarize(r[1], "second")
        rows = [x for x in self.rows() if x.type == "summary"]
        self.assertEqual([x.content for x in rows], ["second"])

    async def test_a_usual_summary_written_later_that_covers_the_start_hides_the_row(self):
        r = await self.turns(4)
        await self.summarize(r[1])
        await self.writer.compaction(summary_text="prefix", covers_from_seq=1, covers_to_seq=view.last_seq(self.ref) - 3)
        self.assertNotIn("summary", self.kinds())


class TestTheCall(SummaryEnv):
    async def test_it_returns_the_row_and_its_id(self):
        r = await self.turns(3)
        out = await self.summarize(r[1])
        self.assertEqual(out["row"].id, out["row_id"])
        self.assertEqual((out["row"].type, out["row"].content), ("summary", "a short summary"))
        self.assertEqual(out["row"].detail["from_message_id"], r[1])
        in_list = [x for x in self.rows() if x.type == "summary"][0]
        self.assertEqual(out["row"].detail, in_list.detail)

    async def test_the_endpoint_returns_it_in_its_response_shape(self):
        from api import conversation_management as cm
        r = await self.turns(3)
        convo = SimpleNamespace(id=self.conv, user_id=self.user, project_id=None)
        with patch.object(cm.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=convo)), \
                patch("config.settings.get_user_session", return_value=SESSION), \
                patch("core.memory.summarizer.summarise", new=AsyncMock(return_value="done")):
            out = await cm.summarize_from(self.conv, cm.SummarizeFromRequest(from_message_id=r[1]), auth={"user_id": self.user}, db=MagicMock())
        resp = cm.SummarizeFromResponse(**out)
        self.assertEqual((resp.row.type, resp.row.detail["messages_covered"], resp.row_id), ("summary", 4, resp.row.id))
