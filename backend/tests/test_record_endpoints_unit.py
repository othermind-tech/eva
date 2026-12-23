# tests/test_record_endpoints_unit.py
"""
TR-07 phase 2: the API endpoints, now served from the record.

The endpoint functions are called directly (as plain coroutines, the way the project's other endpoint tests do) on the real
test database; only the broker, the intent router and the provider-usability gate are replaced.

  * POST /chat                          the user's message goes to the record; a conversation that failed the startup
                                        conversion is refused a new message (409)
  * GET  /conversations/{id}/messages   paged from the record, cursor by message id; empty when there is no record
  * GET  .../messages/{id}              one message
  * DELETE .../messages?from_message_id=   edit and retry: a revert on the record, whole turns, same response
  * GET  .../export                     the live messages, tool turns optional
  * POST .../attachments (conversation reference)   the summary is built from the record and cached beside it
  * POST /conversations/{id}/promote, DELETE /conversations[/{id}]   the record moves and goes with the conversation

Run with:
    pytest tests/test_record_endpoints_unit.py -v
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from api.schemas.requests import ChatRequest
from core.db.models import User
from core.db.repository import DBRepo, ProjectRepo
from core.db.session import AsyncSessionLocal
from core.record import layout, store, view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter


class _Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dirs = []

    def tearDown(self):
        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)

    async def _user(self):
        user_id = f"ep-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
        return user_id

    async def _project(self, user_id):
        workspace = tempfile.mkdtemp(prefix="eva-rec-")
        self.dirs.append(workspace)
        async with AsyncSessionLocal() as db:
            return (await ProjectRepo.create(db, user_id=user_id, name="rec", workspace_path=workspace)).id

    async def _conversation(self, user_id, project_id=None):
        async with AsyncSessionLocal() as db:
            return (await DBRepo.create_conversation(db, user_id=user_id, title="rec", project_id=project_id)).id

    async def _writer(self, user_id, conversation_id, project_id=None):
        return RecordWriter.for_conversation(user_id, conversation_id, project_id=project_id)

    async def _turn(self, writer, question="hello", answer="hi", tool=None):
        ids = {"user": await writer.user_message(question)}
        if tool:
            tc = SimpleNamespace(call_id=f"c-{ids['user'][:4]}", tool_name=tool, arguments={"path": "a"})
            ids["call"] = await writer.model_call({"provider": "p", "model": "m", "text": "looking", "reasoning": "hmm",
                                                   "tool_calls": [{"id": tc.call_id, "name": tool, "arguments": tc.arguments}]})
            ids["result"] = (await writer.tool_results([tc], [(tc, {"ok": True, "result": {"content": "body"}})]))[0]
        ids["answer"] = await writer.model_call({"provider": "p", "model": "m", "text": answer})
        return ids


class TestChatEndpoint(_Case):
    async def _post(self, user_id, request):
        from api import chat as chat_module
        from core.execution import execution_registry
        from core.execution.intent_router import intent_router
        from core.execution.redis_registry import redis_execution_registry
        broker = MagicMock()
        broker.get = AsyncMock(return_value=None)
        broker.hget = AsyncMock(return_value=None)
        async with AsyncSessionLocal() as db:
            with patch("core.chat.guards.get_user_session", return_value={"provider": "groq", "model": "m"}), \
                 patch("core.providers.usability.plan_run", return_value=SimpleNamespace(ok=True)), \
                 patch.object(intent_router, "route", new=AsyncMock(return_value=SimpleNamespace(value="conversational"))), \
                 patch.object(execution_registry, "create_execution_record", new=AsyncMock(return_value=SimpleNamespace(execution_id="ex-1"))), \
                 patch.object(redis_execution_registry, "connect", new=AsyncMock(return_value=broker)), \
                 patch.object(redis_execution_registry, "enqueue_job", new=AsyncMock()):
                return await chat_module.chat_endpoint(request, auth={"user_id": user_id, "session_id": "s"}, db=db)

    async def test_the_user_message_is_recorded(self):
        user_id = await self._user()
        accepted = await self._post(user_id, ChatRequest(message="hello record"))
        conv = accepted["conversation_id"]
        recs = RecordWriter.for_conversation(user_id, conv).records()
        self.assertEqual([(r["kind"], r["canon"]["content"], r["turn"]) for r in recs], [("user", "hello record", 1)])

    async def test_the_response_carries_the_id_of_the_message_just_recorded(self):
        from api.schemas.responses import ChatAcceptedResponse
        user_id = await self._user()
        accepted = await self._post(user_id, ChatRequest(message="hello id"))
        sent = ChatAcceptedResponse(**accepted).user_message_id
        recs = RecordWriter.for_conversation(user_id, accepted["conversation_id"]).records()
        self.assertEqual(sent, recs[0]["id"], "the record id of the user message")
        listed = view.list_messages(StreamRef.conversation(user_id, accepted["conversation_id"]), limit=10)[0]
        self.assertEqual([m.id for m in listed], [sent], "the same id the message list returns")

    async def test_each_message_gets_its_own_id(self):
        user_id = await self._user()
        first = await self._post(user_id, ChatRequest(message="one"))
        second = await self._post(user_id, ChatRequest(message="two", conversation_id=first["conversation_id"]))
        self.assertTrue(first["user_message_id"] and second["user_message_id"])
        self.assertNotEqual(first["user_message_id"], second["user_message_id"])

    async def test_a_message_just_sent_can_be_edited_or_retried_by_the_id_the_response_gave(self):
        """The frontend bug: the UI only had a local id for a message sent in this session, so the cut found nothing."""
        from api import conversation_management as cm
        user_id = await self._user()
        first = await self._post(user_id, ChatRequest(message="Please say hello."))
        conv = first["conversation_id"]
        ref = StreamRef.conversation(user_id, conv)
        await RecordWriter.for_conversation(user_id, conv).model_call({"provider": "p", "model": "m", "text": "hello"})
        async with AsyncSessionLocal() as db:
            cut = await cm.truncate_messages(conv, from_message_id=first["user_message_id"], auth={"user_id": user_id}, db=db)
        self.assertEqual(cut["deleted"] if isinstance(cut, dict) else cut.deleted, 2, "the message and its answer")
        self.assertEqual(view.all_messages(ref), [])
        again = await self._post(user_id, ChatRequest(message="Please say hello.", conversation_id=conv))     # the retry
        self.assertEqual([m.content for m in view.all_messages(ref)], ["Please say hello."], "one message, not a duplicate")
        self.assertNotEqual(again["user_message_id"], first["user_message_id"])

    async def test_a_new_conversation_in_a_project_is_recorded_under_the_project(self):
        user_id = await self._user()
        pid = await self._project(user_id)
        accepted = await self._post(user_id, ChatRequest(message="in a project", project_id=pid))
        folder = layout.conversation_folder(user_id, accepted["conversation_id"])
        self.assertEqual(folder, layout.project_conversation_folder(user_id, pid, accepted["conversation_id"]))

    async def test_a_second_message_continues_the_same_record(self):
        user_id = await self._user()
        first = await self._post(user_id, ChatRequest(message="one"))
        await self._post(user_id, ChatRequest(message="two", conversation_id=first["conversation_id"]))
        recs = RecordWriter.for_conversation(user_id, first["conversation_id"]).records()
        self.assertEqual([(r["canon"]["content"], r["turn"], r["seq"]) for r in recs], [("one", 1, 1), ("two", 2, 2)])

    async def test_a_message_bumps_the_conversation_so_the_list_puts_it_first(self):
        user_id = await self._user()
        first = await self._post(user_id, ChatRequest(message="one"))
        second = await self._post(user_id, ChatRequest(message="other"))
        async with AsyncSessionLocal() as db:
            order = [c.id for c in await DBRepo.list_conversations_for_user(db, user_id)]
        self.assertEqual(order[0], second["conversation_id"])
        await self._post(user_id, ChatRequest(message="back to the first", conversation_id=first["conversation_id"]))
        async with AsyncSessionLocal() as db:
            order = [c.id for c in await DBRepo.list_conversations_for_user(db, user_id)]
        self.assertEqual(order[0], first["conversation_id"])

    async def test_a_failing_record_fails_the_request_instead_of_losing_the_message(self):
        user_id = await self._user()
        with patch.object(store.SegmentLog, "append", side_effect=OSError("disk full")):
            with self.assertRaises(HTTPException) as caught:
                await self._post(user_id, ChatRequest(message="must not be lost silently"))
        self.assertEqual(caught.exception.status_code, 500)

    async def test_a_conversation_that_failed_the_startup_conversion_cannot_be_continued(self):
        from core.record import legacy_startup
        user_id = await self._user()
        conv = await self._conversation(user_id)
        legacy_startup._UNCONVERTED.add(conv)
        self.addCleanup(legacy_startup.reset_for_tests)
        with self.assertRaises(HTTPException) as caught:
            await self._post(user_id, ChatRequest(message="more", conversation_id=conv))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("Start a new conversation", caught.exception.detail)
        self.assertRegex(caught.exception.detail, r"(?i)before the conversation record existed")      # the frontend matches on this
        self.assertFalse(layout.root().exists() and list(layout.root().rglob("*.jsonl")), "nothing was written")

    async def test_another_conversation_is_not_affected_by_one_that_failed(self):
        from core.record import legacy_startup
        user_id = await self._user()
        bad, good = await self._conversation(user_id), await self._conversation(user_id)
        legacy_startup._UNCONVERTED.add(bad)
        self.addCleanup(legacy_startup.reset_for_tests)
        accepted = await self._post(user_id, ChatRequest(message="fine", conversation_id=good))
        self.assertEqual(accepted["conversation_id"], good)

    async def test_an_existing_conversation_with_no_rows_and_no_record_can_be_used(self):
        user_id = await self._user()
        conv = await self._conversation(user_id)
        accepted = await self._post(user_id, ChatRequest(message="first message", conversation_id=conv))
        self.assertEqual(accepted["conversation_id"], conv)


class TestMessageEndpoints(_Case):
    async def _setup(self):
        user_id = await self._user()
        conv = await self._conversation(user_id)
        w = await self._writer(user_id, conv)
        ids = [await self._turn(w, f"q{i}", f"a{i}") for i in range(3)]
        return user_id, conv, w, ids

    async def test_list_pages_from_the_record_newest_first_page_oldest_first(self):
        from api import conversation_management as cm
        user_id, conv, _, ids = await self._setup()
        async with AsyncSessionLocal() as db:
            page = await cm.list_messages(conv, limit=4, before=None, auth={"user_id": user_id}, db=db)
            older = await cm.list_messages(conv, limit=4, before=page.next_cursor, auth={"user_id": user_id}, db=db)
        self.assertEqual([m.content for m in page.messages], ["q1", "a1", "q2", "a2"])
        self.assertTrue(page.has_more)
        self.assertEqual([m.content for m in older.messages], ["q0", "a0"])
        self.assertFalse(older.has_more)

    async def test_list_returns_tool_rows_with_their_call_id(self):
        from api import conversation_management as cm
        user_id = await self._user()
        conv = await self._conversation(user_id)
        await self._turn(await self._writer(user_id, conv), "q", "a", tool="read_file")
        async with AsyncSessionLocal() as db:
            page = await cm.list_messages(conv, limit=100, before=None, auth={"user_id": user_id}, db=db)
        call, result = page.messages[1], page.messages[2]
        self.assertEqual((call.type, result.type, call.tool_call_id == result.tool_call_id), ("tool_call", "tool_result", True))

    async def test_get_one_message(self):
        from api import conversation_management as cm
        user_id, conv, _, ids = await self._setup()
        async with AsyncSessionLocal() as db:
            msg = await cm.get_message(conv, ids[1]["answer"], auth={"user_id": user_id}, db=db)
            self.assertEqual(msg.content, "a1")
            with self.assertRaises(HTTPException) as caught:
                await cm.get_message(conv, "no-such-message", auth={"user_id": user_id}, db=db)
        self.assertEqual(caught.exception.status_code, 404)

    async def test_edit_an_earlier_message_removes_it_and_everything_after(self):
        from api import conversation_management as cm
        user_id, conv, w, ids = await self._setup()
        async with AsyncSessionLocal() as db:
            result = await cm.truncate_messages(conv, from_message_id=ids[1]["user"], auth={"user_id": user_id}, db=db)
        self.assertEqual(result, {"deleted": 4})
        self.assertEqual([r.content for r in view.all_messages(StreamRef.conversation(user_id, conv))], ["q0", "a0"])
        await self._turn(w, "q1 edited", "a1 edited")                     # what the app does next: send the edited text
        self.assertEqual([r.content for r in view.all_messages(StreamRef.conversation(user_id, conv))],
                         ["q0", "a0", "q1 edited", "a1 edited"])

    async def test_retry_removes_only_the_last_turn(self):
        from api import conversation_management as cm
        user_id, conv, _, ids = await self._setup()
        async with AsyncSessionLocal() as db:
            result = await cm.truncate_messages(conv, from_message_id=ids[2]["user"], auth={"user_id": user_id}, db=db)
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(len(view.all_messages(StreamRef.conversation(user_id, conv))), 4)

    async def test_an_assistant_row_id_cannot_leave_half_a_turn_behind(self):
        from api import conversation_management as cm
        user_id = await self._user()
        conv = await self._conversation(user_id)
        w = await self._writer(user_id, conv)
        await self._turn(w, "q0", "a0")
        second = await self._turn(w, "q1", "a1", tool="read_file")
        async with AsyncSessionLocal() as db:
            await cm.truncate_messages(conv, from_message_id=second["result"], auth={"user_id": user_id}, db=db)
        self.assertEqual([r.content for r in view.all_messages(StreamRef.conversation(user_id, conv))], ["q0", "a0"])

    async def test_an_unknown_message_removes_nothing(self):
        from api import conversation_management as cm
        user_id, conv, _, _ = await self._setup()
        async with AsyncSessionLocal() as db:
            result = await cm.truncate_messages(conv, from_message_id="nope", auth={"user_id": user_id}, db=db)
        self.assertEqual(result, {"deleted": 0})
        self.assertEqual(len(view.all_messages(StreamRef.conversation(user_id, conv))), 6)

    async def test_another_users_conversation_is_not_reachable(self):
        from api import conversation_management as cm
        user_id, conv, _, ids = await self._setup()
        intruder = await self._user()
        async with AsyncSessionLocal() as db:
            for call in (cm.list_messages(conv, limit=10, before=None, auth={"user_id": intruder}, db=db),
                         cm.get_message(conv, ids[0]["user"], auth={"user_id": intruder}, db=db),
                         cm.truncate_messages(conv, from_message_id=ids[0]["user"], auth={"user_id": intruder}, db=db)):
                with self.assertRaises(HTTPException) as caught:
                    await call
                self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(len(view.all_messages(StreamRef.conversation(user_id, conv))), 6)

    async def test_export_json_has_the_live_messages_and_reasoning_and_can_leave_tool_turns_out(self):
        from api import conversation_management as cm
        user_id = await self._user()
        conv = await self._conversation(user_id)
        await self._turn(await self._writer(user_id, conv), "q", "a", tool="read_file")
        async with AsyncSessionLocal() as db:
            full = await cm.export_conversation(conv, format="json", include_tool_calls=True, auth={"user_id": user_id}, db=db)
            plain = await cm.export_conversation(conv, format="json", include_tool_calls=False, auth={"user_id": user_id}, db=db)
        self.assertEqual([m.role for m in full.messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(full.messages[1].reasoning, "hmm")
        self.assertEqual([m.role for m in plain.messages], ["user", "assistant"])

    async def test_the_message_list_and_the_export_carry_reasoning_and_the_notice_rows(self):
        from api import conversation_management as cm
        user_id = await self._user()
        conv = await self._conversation(user_id)
        w = await self._writer(user_id, conv)
        await self._turn(w, "q", "a", tool="read_file")
        await w.event("gate", {"gate": "tool_approval", "event": "resolved", "call_id": "c", "tool_name": "shell",
                               "approved": False, "timed_out": False})
        await w.event("plan", {"event": "final", "status": "completed", "goal": "g", "steps": [{"index": 0, "status": "completed"}]})
        await w.event("error", {"message": "provider down", "error_type": "unavailable"})
        async with AsyncSessionLocal() as db:
            page = await cm.list_messages(conv, limit=50, before=None, auth={"user_id": user_id}, db=db)
            export = await cm.export_conversation(conv, format="json", include_tool_calls=False, auth={"user_id": user_id}, db=db)
            one = await cm.get_message(conv, page.messages[-2].id, auth={"user_id": user_id}, db=db)
        self.assertEqual([m.type for m in page.messages], [None, "tool_call", "tool_result", "text", "approval", "plan", "error"])
        self.assertEqual(page.messages[1].reasoning, "hmm")
        self.assertEqual((page.messages[-2].detail["steps_completed"], page.messages[-1].detail["error_type"]), (1, "unavailable"))
        self.assertEqual((one.type, one.detail["goal"]), ("plan", "g"))
        self.assertEqual([m.type for m in export.messages if m.type in ("approval", "plan", "error")], ["approval", "plan", "error"],
                         "the export keeps them even without the tool turns")
        self.assertEqual(export.messages[-1].content, "provider down")

    async def test_export_markdown_and_text_do_not_include_what_was_rewound(self):
        from api import conversation_management as cm
        user_id, conv, w, ids = await self._setup()
        async with AsyncSessionLocal() as db:
            await cm.truncate_messages(conv, from_message_id=ids[1]["user"], auth={"user_id": user_id}, db=db)
            md = await cm.export_conversation(conv, format="markdown", include_tool_calls=True, auth={"user_id": user_id}, db=db)
            txt = await cm.export_conversation(conv, format="text", include_tool_calls=True, auth={"user_id": user_id}, db=db)
        for body in (md.body.decode("utf-8"), txt.body.decode("utf-8")):
            self.assertIn("q0", body)
            self.assertNotIn("q1", body)
            self.assertNotIn("q2", body)


class TestConversationWithNoRecord(_Case):
    """A conversation row with no record (nothing said in it yet, or it could not be converted) simply has no messages."""

    async def test_list_and_export_are_empty_and_a_message_is_not_found(self):
        from api import conversation_management as cm
        user_id = await self._user()
        conv = await self._conversation(user_id)
        async with AsyncSessionLocal() as db:
            page = await cm.list_messages(conv, limit=10, before=None, auth={"user_id": user_id}, db=db)
            export = await cm.export_conversation(conv, format="json", include_tool_calls=True, auth={"user_id": user_id}, db=db)
            with self.assertRaises(HTTPException) as caught:
                await cm.get_message(conv, "anything", auth={"user_id": user_id}, db=db)
        self.assertEqual((page.messages, page.has_more, page.next_cursor), ([], False, None))
        self.assertEqual(export.message_count, 0)
        self.assertEqual(caught.exception.status_code, 404)

    async def test_truncate_cuts_nothing(self):
        from api import conversation_management as cm
        user_id = await self._user()
        conv = await self._conversation(user_id)
        async with AsyncSessionLocal() as db:
            result = await cm.truncate_messages(conv, from_message_id="anything", auth={"user_id": user_id}, db=db)
        self.assertEqual(result, {"deleted": 0})

    async def test_a_rewind_is_refused_with_the_reason(self):
        from api import conversation_management as cm
        user_id = await self._user()
        conv = await self._conversation(user_id)
        async with AsyncSessionLocal() as db:
            with self.assertRaises(HTTPException) as caught:
                await cm._owned_convo_with_record(conv, user_id, db)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("no record", caught.exception.detail)


class TestConversationReference(_Case):
    async def _attach(self, user_id, into, ref):
        from api import conversation_management as cm
        body = cm.ConversationAttachmentLinkRequest(conversation_ref_id=ref)
        async with AsyncSessionLocal() as db:
            with patch("config.settings.get_user_session", return_value={"provider": "groq", "model": "m"}):
                return await cm.link_attachment_to_conversation(into, body, auth={"user_id": user_id}, db=db)

    async def test_a_short_conversation_is_summarised_in_code_from_its_record_and_injected_as_context(self):
        user_id = await self._user()
        ref, into = await self._conversation(user_id), await self._conversation(user_id)
        await self._turn(await self._writer(user_id, ref), "what is the capital of France?", "Paris.")
        out = await self._attach(user_id, into, ref)
        injected = view.get_message(StreamRef.conversation(user_id, into), out.message_id)
        self.assertEqual(injected.type, "attachment_context")
        self.assertIn("[CONVERSATION REFERENCE]", injected.content)
        self.assertIn("**User:** what is the capital of France?", injected.content)
        self.assertIn("**Assistant:** Paris.", injected.content)
        self.assertNotIn("conversation.jsonl", injected.content, "the agent is not pointed at a raw transcript any more")

    async def test_context_that_was_attached_to_the_referenced_conversation_is_not_part_of_its_summary(self):
        user_id = await self._user()
        ref, into = await self._conversation(user_id), await self._conversation(user_id)
        w = await self._writer(user_id, ref)
        await w.user_message("[FILE ATTACHMENT] SECRET-ATTACHED-TEXT", subtype="attachment_context")
        await self._turn(w, "a real question", "a real answer")
        out = await self._attach(user_id, into, ref)
        text = view.get_message(StreamRef.conversation(user_id, into), out.message_id).content
        self.assertIn("a real question", text)
        self.assertNotIn("SECRET-ATTACHED-TEXT", text)

    async def test_the_summary_is_cached_beside_the_record_until_the_conversation_changes(self):
        from core.record.backend import get_backend
        user_id = await self._user()
        ref, into = await self._conversation(user_id), await self._conversation(user_id)
        w = await self._writer(user_id, ref)
        await self._turn(w, "first", "one")
        await self._attach(user_id, into, ref)
        cached = get_backend().read_aux(StreamRef.conversation(user_id, ref), "reference-summary.md")
        self.assertTrue(cached.startswith("<!-- seq:2 -->\n"))
        get_backend().write_aux(StreamRef.conversation(user_id, ref), "reference-summary.md", "<!-- seq:2 -->\nCACHED TEXT")
        out = await self._attach(user_id, into, ref)
        self.assertIn("CACHED TEXT", view.get_message(StreamRef.conversation(user_id, into), out.message_id).content)
        await self._turn(w, "second", "two")                              # the record moved on: the cache is stale
        out = await self._attach(user_id, into, ref)
        text = view.get_message(StreamRef.conversation(user_id, into), out.message_id).content
        self.assertNotIn("CACHED TEXT", text)
        self.assertIn("second", text)

    async def test_what_was_rewound_is_not_in_the_summary(self):
        user_id = await self._user()
        ref, into = await self._conversation(user_id), await self._conversation(user_id)
        w = await self._writer(user_id, ref)
        await self._turn(w, "keep me", "kept")
        gone = await self._turn(w, "REMOVED question", "REMOVED answer")
        await view.truncate_from(StreamRef.conversation(user_id, ref), gone["user"])
        out = await self._attach(user_id, into, ref)
        text = view.get_message(StreamRef.conversation(user_id, into), out.message_id).content
        self.assertIn("keep me", text)
        self.assertNotIn("REMOVED", text)

    async def test_a_conversation_with_no_messages_is_referenced_as_empty(self):
        user_id = await self._user()
        ref, into = await self._conversation(user_id), await self._conversation(user_id)
        out = await self._attach(user_id, into, ref)
        text = view.get_message(StreamRef.conversation(user_id, into), out.message_id).content
        self.assertIn("has no messages", text)


class TestPromoteEndpoint(_Case):
    async def _promote(self, user_id, conv, pid):
        from api import conversation_management as cm
        async with AsyncSessionLocal() as db:
            return await cm.promote_conversation_files(conv, cm.PromoteFilesRequest(project_id=pid, files=[]),
                                                       auth={"user_id": user_id}, db=db)

    async def test_the_record_moves_into_the_project_folder_with_its_segments(self):
        user_id = await self._user()
        pid = await self._project(user_id)
        conv = await self._conversation(user_id)
        await (await self._writer(user_id, conv)).user_message("before the move")
        flat = layout.flat_conversation_folder(user_id, conv)
        self.assertTrue(flat.is_dir())
        result = await self._promote(user_id, conv, pid)
        self.assertEqual(result["scenario"], "attach")
        moved = layout.project_conversation_folder(user_id, pid, conv)
        self.assertTrue((moved / "0001.jsonl").exists() and (moved / "meta.json").exists())
        self.assertFalse(flat.exists())

    async def test_the_messages_are_the_same_after_the_move_and_a_new_one_continues_the_record(self):
        user_id = await self._user()
        pid = await self._project(user_id)
        conv = await self._conversation(user_id)
        w = await self._writer(user_id, conv)
        await self._turn(w, "before", "answer")
        await self._promote(user_id, conv, pid)
        await self._turn(await self._writer(user_id, conv, pid), "after", "answer 2")
        self.assertEqual([r.content for r in view.all_messages(StreamRef.conversation(user_id, conv, pid))],
                         ["before", "answer", "after", "answer 2"])
        self.assertEqual([r["seq"] for r in RecordWriter.for_conversation(user_id, conv, pid).records()], [1, 2, 3, 4])

    async def test_promoting_a_conversation_that_has_no_record_is_fine(self):
        user_id = await self._user()
        pid = await self._project(user_id)
        conv = await self._conversation(user_id)
        self.assertEqual((await self._promote(user_id, conv, pid))["project_id"], pid)

    async def test_a_failing_move_does_not_fail_the_promotion(self):
        user_id = await self._user()
        pid = await self._project(user_id)
        conv = await self._conversation(user_id)
        await (await self._writer(user_id, conv)).user_message("x")
        with patch.object(layout, "move_conversation_to_project", side_effect=OSError("locked")):
            self.assertEqual((await self._promote(user_id, conv, pid))["project_id"], pid)


class TestDeleteEndpoints(_Case):
    async def test_deleting_a_conversation_removes_its_record_only(self):
        from api import conversation_management as cm
        user_id = await self._user()
        keep, drop = await self._conversation(user_id), await self._conversation(user_id)
        await (await self._writer(user_id, keep)).user_message("a")
        await (await self._writer(user_id, drop)).user_message("b")
        async with AsyncSessionLocal() as db:
            await cm.delete_conversation(drop, auth={"user_id": user_id}, db=db)
        self.assertFalse(layout.flat_conversation_folder(user_id, drop).exists())
        self.assertTrue(layout.flat_conversation_folder(user_id, keep).exists())

    async def test_deleting_a_project_conversation_removes_it_from_the_project_folder(self):
        from api import conversation_management as cm
        user_id = await self._user()
        pid = await self._project(user_id)
        conv = await self._conversation(user_id, pid)
        await (await self._writer(user_id, conv, pid)).user_message("x")
        folder = layout.project_conversation_folder(user_id, pid, conv)
        self.assertTrue(folder.is_dir())
        async with AsyncSessionLocal() as db:
            await cm.delete_conversation(conv, auth={"user_id": user_id}, db=db)
        self.assertFalse(folder.exists())

    async def test_another_users_conversation_and_its_record_are_untouched(self):
        from api import conversation_management as cm
        owner, intruder = await self._user(), await self._user()
        conv = await self._conversation(owner)
        await (await self._writer(owner, conv)).user_message("x")
        async with AsyncSessionLocal() as db:
            with self.assertRaises(HTTPException):
                await cm.delete_conversation(conv, auth={"user_id": intruder}, db=db)
        self.assertTrue(layout.flat_conversation_folder(owner, conv).exists())

    async def test_deleting_all_removes_the_users_records_but_not_anothers_or_daemon_runs(self):
        from api import conversation_management as cm
        user_id, other = await self._user(), await self._user()
        pid = await self._project(user_id)
        a, b = await self._conversation(user_id), await self._conversation(user_id, pid)
        c = await self._conversation(other)
        await (await self._writer(user_id, a)).user_message("1")
        await (await self._writer(user_id, b, pid)).user_message("2")
        await (await self._writer(other, c)).user_message("3")
        run = RecordWriter.for_daemon_run(user_id, "d1", "r1")
        await run.user_message("trigger", subtype="daemon_trigger")
        async with AsyncSessionLocal() as db:
            await cm.delete_all_conversations(auth={"user_id": user_id}, db=db)
        self.assertFalse(layout.flat_conversation_folder(user_id, a).exists())
        self.assertFalse(layout.project_conversation_folder(user_id, pid, b).exists())
        self.assertTrue(layout.flat_conversation_folder(other, c).exists())
        self.assertTrue(run.folder.exists())


class TestTraceEndpointReader(_Case):
    async def test_the_trace_after_a_run_is_built_from_the_record_including_reasoning(self):
        from api.executions import _trace_from_db
        user_id = await self._user()
        conv = await self._conversation(user_id)
        await self._turn(await self._writer(user_id, conv), "q", "the answer", tool="read_file")
        steps = await _trace_from_db(user_id, conv)
        types_and_text = [(s.type, s.content) for s in steps]
        self.assertIn(("text", "the answer"), types_and_text)
        self.assertIn(("reasoning", "hmm"), types_and_text, "the reasoning the old table never kept is in the trace now")


if __name__ == "__main__":
    unittest.main()
