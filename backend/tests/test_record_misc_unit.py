# tests/test_record_misc_unit.py
"""
TR-07 phase 2: two small pieces the other record test files do not reach.

  * the cancelled-run rollback in ``_finalize_execution``: a cancelled or aborted execution reverts its own tool rounds (the
    exact cut at the first model call that used tools; the user's message stays), a finished one is left alone
  * ``messages_for_reader``: the title generator, the memory extractor, the project updater and the trace read a
    conversation's words from the record, or from the old rows when the conversation predates it

Run with:
    pytest tests/test_record_misc_unit.py -v
"""

from __future__ import annotations

import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.db.models import User
from core.db.repository import DBRepo
from core.db.session import AsyncSessionLocal
from core.execution.models import ExecutionStatus
from core.record import view
from core.record.backend import StreamRef
from core.record.readers import messages_for_reader
from core.record.recorder import RecordWriter


class TestCancelledRunRollback(unittest.IsolatedAsyncioTestCase):
    async def _finalize(self, status, anchor, project_id=None):
        from core.execution import worker_finalize
        execution = SimpleNamespace(status=status, project_workspace=None)
        with patch.object(worker_finalize.memory_extractor, "extract_and_store", new=AsyncMock()), \
             patch.object(worker_finalize.title_generator, "generate_and_save", new=AsyncMock()), \
             patch.object(worker_finalize, "_flush_metrics", new=AsyncMock()):
            await worker_finalize._finalize_execution(
                execution_id="e1", execution=execution, conversation_id="c1", user_id="u1", execution_mode="conversational",
                session={}, resolved_project_id=project_id, project_status=None, captured_context={},
                first_tool_step_msg_id=anchor,
            )

    async def _conversation_with_a_tool_round(self, project_id=None):
        w = RecordWriter.for_conversation("u1", "c1", project_id=project_id, execution_id="e1")
        await w.user_message("do the thing")
        tc = SimpleNamespace(call_id="a", tool_name="shell", arguments={"cmd": "x"})
        await w.model_call({"text": "CANCELLED-NARRATION", "tool_calls": [{"id": "a", "name": "shell", "arguments": {"cmd": "x"}}]})
        await w.tool_results([tc], [(tc, {"ok": True, "result": "CANCELLED-RESULT"})])
        return w

    async def test_a_cancelled_execution_reverts_its_tool_rounds_and_keeps_the_question(self):
        w = await self._conversation_with_a_tool_round()
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        rows = view.all_messages(StreamRef.conversation("u1", "c1"))
        self.assertEqual([(r.role, r.content) for r in rows], [("user", "do the thing")])
        self.assertEqual([r["kind"] for r in w.records()][-1], "revert")

    # -- a refused tool call stays visible (the rollback cuts the run from its first tool round, and the decision with it) --

    async def _run_where_the_user_refused(self, *, approved=False, timed_out=False, execution_id="e1", gate="tool_approval", project_id=None):
        w = RecordWriter.for_conversation("u1", "c1", project_id=project_id, execution_id=execution_id)
        await w.user_message("write the file")
        await w.model_call({"text": "CANCELLED-NARRATION", "tool_calls": [{"id": "a", "name": "write_file", "arguments": {"path": "x"}}]})
        await w.event("gate", {"gate": gate, "event": "requested", "call_id": "a", "tool_name": "write_file"})
        await w.event("gate", {"gate": gate, "event": "resolved", "call_id": "a", "tool_name": "write_file", "scope": "tool",
                               "approved": approved, "timed_out": timed_out, "authority": "mutating", "args_preview": "path=x"})
        return w

    async def test_a_refused_tool_call_is_still_on_the_record_after_the_run_is_rolled_back(self):
        w = await self._run_where_the_user_refused()
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        rows = view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True)
        self.assertEqual([(r.role, r.type, r.content) for r in rows], [("user", None, "write the file"), ("assistant", "approval", "Denied: write_file")])
        self.assertEqual((rows[1].detail["decision"], rows[1].detail["tool_name"], rows[1].detail["args_preview"], rows[1].detail["call_id"]),
                         ("denied", "write_file", "path=x", "a"))
        self.assertEqual(rows[1].tool_call_id, "a")

    async def test_the_model_call_and_the_request_stay_rolled_back(self):
        w = await self._run_where_the_user_refused()
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        live = view.live_records(StreamRef.conversation("u1", "c1"))
        self.assertEqual([(r["kind"], (r.get("canon") or {}).get("event")) for r in live], [("user", None), ("gate", "resolved")])
        self.assertNotIn("CANCELLED-NARRATION", str(live))

    async def test_the_model_never_reads_the_refusal_back(self):
        from tests.test_record_history_unit import _build
        w = await self._run_where_the_user_refused()
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        await w.user_message("hello again")
        messages = (await _build(w)).messages
        self.assertEqual([m["content"] for m in messages], ["write the file", "hello again"])

    async def test_a_prompt_that_timed_out_is_kept_as_well(self):
        w = await self._run_where_the_user_refused(timed_out=True)
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        rows = view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True)
        self.assertEqual([(r.type, r.detail["decision"]) for r in rows if r.type == "approval"], [("approval", "timed_out")])

    async def test_an_approved_call_is_not_kept_it_goes_with_its_tool_round(self):
        w = await self._run_where_the_user_refused(approved=True)
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        self.assertEqual([r.type for r in view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True)], [None])

    async def test_only_a_tool_approval_is_kept_not_another_gate(self):
        w = await self._run_where_the_user_refused(gate="step_extension")
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        self.assertEqual([r.type for r in view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True)], [None])

    async def test_a_stop_by_the_user_leaves_no_refusal(self):
        w = await self._conversation_with_a_tool_round()
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        self.assertEqual([r.type for r in view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True)], [None])

    async def test_a_refusal_in_an_earlier_run_is_not_written_again(self):
        w = await self._run_where_the_user_refused(execution_id="old")                   # an earlier run that was refused
        w2 = RecordWriter.for_conversation("u1", "c1", execution_id="e1")                  # the run that is cancelled now
        await w2.user_message("next")
        tc = SimpleNamespace(call_id="b", tool_name="shell", arguments={})
        await w2.model_call({"text": "", "tool_calls": [{"id": "b", "name": "shell", "arguments": {}}]})
        await w2.tool_results([tc], [(tc, {"ok": True})])
        await self._finalize(ExecutionStatus.CANCELLED, [w2.first_tool_round_id])
        refusals = [r for r in view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True) if r.type == "approval"]
        self.assertEqual(len(refusals), 1, "the earlier refusal is untouched and is not duplicated")

    async def test_a_refusal_before_the_cut_is_not_duplicated(self):
        w = await self._run_where_the_user_refused(execution_id="e1")
        w2 = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        tc = SimpleNamespace(call_id="b", tool_name="shell", arguments={})
        await w2.user_message("and then")
        await w2.model_call({"text": "", "tool_calls": [{"id": "b", "name": "shell", "arguments": {}}]})
        await w2.tool_results([tc], [(tc, {"ok": True})])
        await self._finalize(ExecutionStatus.CANCELLED, [w2.first_tool_round_id])
        refusals = [r for r in view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True) if r.type == "approval"]
        self.assertEqual(len(refusals), 1)

    async def test_a_refusal_in_a_project_conversation_is_kept_in_the_project_folder(self):
        w = await self._run_where_the_user_refused(project_id="p1")
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id], project_id="p1")
        rows = view.all_messages(StreamRef.conversation("u1", "c1", "p1"), with_notices=True)
        self.assertEqual([r.type for r in rows], [None, "approval"])

    async def test_a_finished_run_keeps_its_own_record_and_writes_nothing_more(self):
        w = await self._run_where_the_user_refused()
        before = len(w.records())
        await self._finalize(ExecutionStatus.COMPLETED, [w.first_tool_round_id])
        self.assertEqual(len(w.records()), before)

    async def test_a_failing_rewrite_does_not_stop_the_rest_of_the_finalize(self):
        w = await self._run_where_the_user_refused()
        with patch("core.record.recorder.RecordWriter.event", new=AsyncMock(side_effect=OSError("locked"))):
            await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        self.assertEqual([r.type for r in view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True)], [None])

    async def test_a_cancelled_plan_run_takes_its_plan_back_too(self):
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("do the thing")
        await w.event("plan", {"event": "executing", "goal": "PLAN-GOAL", "steps": []})
        tc = SimpleNamespace(call_id="a", tool_name="shell", arguments={})
        await w.model_call({"text": "", "tool_calls": [{"id": "a", "name": "shell", "arguments": {}}]})
        await w.tool_results([tc], [(tc, {"ok": True})])
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])
        self.assertEqual([r.content for r in view.all_messages(StreamRef.conversation("u1", "c1"))], ["do the thing"])
        live_kinds = [r["kind"] for r in view.live_records(StreamRef.conversation("u1", "c1"))]
        self.assertEqual(live_kinds, ["user"], "the plan is gone with the tool rounds")

    async def test_an_aborted_execution_is_rolled_back_too(self):
        w = await self._conversation_with_a_tool_round()
        await self._finalize(ExecutionStatus.ABORTED, [w.first_tool_round_id])
        self.assertEqual(len(view.all_messages(StreamRef.conversation("u1", "c1"))), 1)

    async def test_a_completed_execution_is_left_alone(self):
        w = await self._conversation_with_a_tool_round()
        await self._finalize(ExecutionStatus.COMPLETED, [w.first_tool_round_id])
        self.assertEqual(len(view.all_messages(StreamRef.conversation("u1", "c1"))), 3)
        self.assertNotIn("revert", [r["kind"] for r in w.records()])

    async def test_a_cancelled_execution_that_never_used_a_tool_has_nothing_to_roll_back(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("hello")
        await self._finalize(ExecutionStatus.CANCELLED, [])
        self.assertEqual(len(view.all_messages(StreamRef.conversation("u1", "c1"))), 1)

    async def test_the_rollback_finds_a_project_conversation_in_its_project_folder(self):
        w = await self._conversation_with_a_tool_round(project_id="p1")
        await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id], project_id="p1")
        self.assertEqual(len(view.all_messages(StreamRef.conversation("u1", "c1", "p1"))), 1)

    async def test_a_rollback_that_fails_is_logged_and_does_not_stop_the_rest_of_the_finalize(self):
        w = await self._conversation_with_a_tool_round()
        with patch("core.record.view.truncate_from", new=AsyncMock(side_effect=OSError("locked"))):
            with self.assertLogs("core.execution.worker_finalize", level="WARNING"):
                await self._finalize(ExecutionStatus.CANCELLED, [w.first_tool_round_id])


class TestMessagesForReader(unittest.IsolatedAsyncioTestCase):
    async def _conversation(self, project_id=None):
        user_id = f"rd-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
            convo = await DBRepo.create_conversation(db, user_id=user_id, title="rd", project_id=project_id)
        return user_id, convo.id

    async def test_it_reads_the_record_oldest_first_and_only_live_messages(self):
        user_id, conv = await self._conversation()
        w = RecordWriter.for_conversation(user_id, conv)
        await w.user_message("one")
        await w.model_call({"text": "a1"})
        two = await w.user_message("two")
        await w.model_call({"text": "a2"})
        await view.truncate_from(StreamRef.conversation(user_id, conv), two)
        self.assertEqual([m.content for m in await messages_for_reader(user_id, conv)], ["one", "a1"])

    async def test_it_finds_a_project_conversation_without_being_told_the_project(self):
        user_id, conv = await self._conversation()
        async with AsyncSessionLocal() as db:
            await DBRepo.set_conversation_project_id(db, conv, "proj-1")
        await RecordWriter.for_conversation(user_id, conv, project_id="proj-1").user_message("in a project")
        self.assertEqual([m.content for m in await messages_for_reader(user_id, conv)], ["in a project"])



    async def test_a_conversation_with_nothing_is_an_empty_list(self):
        user_id, conv = await self._conversation()
        self.assertEqual(await messages_for_reader(user_id, conv), [])

    async def test_an_open_session_can_be_passed_in(self):
        user_id, conv = await self._conversation()
        await RecordWriter.for_conversation(user_id, conv).user_message("hello")
        async with AsyncSessionLocal() as db:
            self.assertEqual([m.content for m in await messages_for_reader(user_id, conv, db=db)], ["hello"])


if __name__ == "__main__":
    unittest.main()
