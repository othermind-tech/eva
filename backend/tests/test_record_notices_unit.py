# tests/test_record_notices_unit.py
"""
TR-07 phase 3: what a reload shows that the live view showed. The frontend found, on a real run, that a reloaded conversation
lacked the reasoning and the plan summary; the owner also asked for approval-gate decisions and for the failure that ended a
run. Everything was on the record already or cheap to put there; the message list did not show it.

  * reasoning     the first row of a tool round and an answer carry it in the API response (the response model dropped it)
  * plan row      one row where the plan finished: goal, criteria, each step's closing status, the counts, the replans
  * approval row  one row per decision at a gate (tool approval, plan approval, step limit); the opening of a gate is no row
  * error row     the failure that ended a run, written by both runners (the model never reads it back)
  * readers       the title generator, memory extractor and project updater never get a notice row; the export does
  * history       a tool round whose call needed approval still gets its result back (a gate record sits between the two)

Run with:
    pytest tests/test_record_notices_unit.py -v
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from api.schemas.responses import MessageResponse, PaginatedMessagesResponse
from core.record import history, view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter

from tests.test_record_history_unit import _build as _build_history
from tests.test_record_view_unit import _call, _ref


def _final_plan(statuses=("completed", "failed", "completed", "completed"), replans=1, status="completed", replaced=()):
    return {"event": "final", "status": status, "replans": replans, "goal": "make it work", "success_criteria": ["it runs"],
            "steps": [{"index": i, "title": f"step {i}", "description": f"do {i}", "tool_hint": "shell", "status": s,
                       **({"replaced": True} if i in replaced else {})}
                      for i, s in enumerate(statuses)]}


async def _round_with_gate(w, *, approved=True, with_result=True):
    """user, a tool call that needed approval, the gate opening and closing, the result, the answer."""
    user = await w.user_message("write the file")
    tc = _call("call-1", "write_file", {"path": "a.txt"})
    call = await w.model_call({"provider": "p", "model": "m", "text": "writing", "reasoning": "need to write",
                               "tool_calls": [{"id": "call-1", "name": "write_file", "arguments": {"path": "a.txt"}}]})
    await w.event("gate", {"gate": "tool_approval", "event": "requested", "call_id": "call-1", "tool_name": "write_file"})
    gate = await w.event("gate", {"gate": "tool_approval", "event": "resolved", "call_id": "call-1", "tool_name": "write_file",
                                  "scope": "once", "approved": approved, "timed_out": False, "authority": "mutating",
                                  "args_preview": "path=a.txt", "note": None})
    result = None
    if with_result:
        result = (await w.tool_results([tc], [(tc, {"ok": approved, "result": {"content": "written"}})]))[0]
    answer = await w.model_call({"provider": "p", "model": "m", "text": "done"})
    return {"user": user, "call": call, "gate": gate, "result": result, "answer": answer}


class TestReasoning(unittest.IsolatedAsyncioTestCase):
    async def test_the_response_carries_the_reasoning_of_a_tool_round_and_of_an_answer(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("hi")
        await w.model_call({"provider": "p", "model": "m", "text": "looking", "reasoning": "first thought",
                            "tool_calls": [{"id": "c", "name": "read_file", "arguments": {}}]})
        await w.model_call({"provider": "p", "model": "m", "text": "the answer", "reasoning": "closing thought"})
        rows, _, _ = view.list_messages(_ref(), limit=50)
        page = PaginatedMessagesResponse(messages=rows, has_more=False, next_cursor=None)
        self.assertEqual([m.reasoning for m in page.messages], [None, "first thought", "closing thought"])

    async def test_a_message_fetched_by_id_carries_it_too(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("hi")
        answer = await w.model_call({"provider": "p", "model": "m", "text": "ok", "reasoning": "because"})
        self.assertEqual(MessageResponse.model_validate(view.get_message(_ref(), answer)).reasoning, "because")

    async def test_a_row_without_reasoning_has_none_not_an_error(self):
        w = RecordWriter.for_conversation("u1", "c1")
        user = await w.user_message("hi")
        self.assertIsNone(MessageResponse.model_validate(view.get_message(_ref(), user)).reasoning)


class TestPlanRow(unittest.IsolatedAsyncioTestCase):
    async def _conversation(self, **plan_args):
        w = RecordWriter.for_conversation("u1", "c1", )
        user = await w.user_message("do the thing")
        await w.event("plan", {"event": "proposed", "plan": {"steps": [1]}})
        await w.event("plan", {"event": "decided", "decision": "approve", "plan": None, "reason": None, "timed_out": False})
        await w.event("plan", {"event": "executing", "goal": "make it work", "steps": []})
        answer = await w.model_call({"provider": "p", "model": "m", "text": "all done"})
        plan = await w.event("plan", _final_plan(**plan_args))
        return w, user, answer, plan

    async def test_one_row_where_the_plan_finished_with_the_closing_state(self):
        _, user, answer, plan = await self._conversation()
        rows = view.all_messages(_ref(), with_notices=True)
        self.assertEqual([r.type for r in rows], [None, "approval", "text", "plan"],
                         "proposed and executing are not rows; the decision and the closing plan are")
        row = rows[-1]
        self.assertEqual((row.id, row.role, row.record_kind), (plan, "assistant", "plan"))
        d = row.detail
        self.assertEqual((d["status"], d["goal"], d["success_criteria"], d["replans"]), ("completed", "make it work", ["it runs"], 1))
        self.assertEqual((d["steps_total"], d["steps_completed"], d["steps_failed"], d["steps_skipped"]), (4, 3, 0, 0),
                         "a plan that completed has no failures, whatever its history")
        self.assertEqual([s["status"] for s in d["steps"]], ["completed", "failed", "completed", "completed"])
        self.assertEqual(d["steps"][0]["title"], "step 0")
        self.assertEqual(d["steps"][0]["tool_hint"], "shell")
        self.assertEqual(row.content, "Plan completed: 3 of 4 steps, 1 replan")

    async def test_the_text_line_counts_replans_and_leaves_them_out_when_there_were_none(self):
        await self._conversation(statuses=("completed", "completed"), replans=0)
        self.assertEqual(view.all_messages(_ref(), with_notices=True)[-1].content, "Plan completed: 2 of 2 steps")
        RecordWriter.for_conversation("u1", "c2")
        w = RecordWriter.for_conversation("u1", "c2")
        await w.user_message("x")
        await w.event("plan", _final_plan(replans=2, status="failed"))
        self.assertEqual(view.all_messages(_ref("c2"), with_notices=True)[-1].content, "Plan failed: 3 of 4 steps, 1 failed, 2 replans")

    async def _plan_detail(self, **plan_args):
        w = RecordWriter.for_conversation("u1", "c9")
        await w.user_message("go")
        await w.event("plan", _final_plan(**plan_args))
        return view.all_messages(_ref("c9"), with_notices=True)[-1]

    async def test_a_step_that_was_replaced_is_marked_and_is_not_a_failure(self):
        row = await self._plan_detail(statuses=("completed", "failed", "completed"), replaced=(1,), status="completed", replans=1)
        d = row.detail
        self.assertEqual([s["status"] for s in d["steps"]], ["completed", "failed", "completed"], "the step keeps its status")
        self.assertEqual([s.get("replaced") for s in d["steps"]], [None, True, None])
        self.assertEqual((d["steps_failed"], d["steps_completed"], d["steps_total"]), (0, 2, 3))
        self.assertEqual(row.content, "Plan completed: 2 of 3 steps, 1 replan")

    async def test_a_plan_that_failed_counts_only_the_failures_nothing_replaced(self):
        row = await self._plan_detail(statuses=("completed", "failed", "failed", "pending"), replaced=(1,), status="failed", replans=1)
        self.assertEqual(row.detail["steps_failed"], 1)
        self.assertEqual(row.content, "Plan failed: 1 of 4 steps, 1 failed, 1 replan")

    async def test_an_older_record_without_the_marks_counts_every_failure_of_a_failed_plan_and_none_of_a_completed_one(self):
        failed = await self._plan_detail(statuses=("failed", "failed", "completed"), status="failed", replans=0)
        self.assertEqual(failed.detail["steps_failed"], 2)
        done = await self._plan_detail(statuses=("failed", "completed"), status="completed", replans=1)
        self.assertEqual(done.detail["steps_failed"], 0)

    async def test_skipped_steps_are_counted_apart_and_not_as_completed(self):
        row = await self._plan_detail(statuses=("completed", "skipped", "skipped", "completed"), status="completed", replans=0)
        d = row.detail
        self.assertEqual((d["steps_completed"], d["steps_skipped"], d["steps_failed"], d["steps_total"]), (2, 2, 0, 4))
        self.assertEqual(row.content, "Plan completed: 2 of 4 steps, 2 skipped")

    async def test_the_model_does_not_read_the_counts_or_the_marks(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        await w.event("plan", {"event": "executing", "goal": "g", "steps": []})
        await w.event("plan", _final_plan(statuses=("completed", "failed"), replaced=(1,), replans=1))
        await w.user_message("next")
        text = str((await _build_history(w)).messages)
        self.assertNotIn("replaced", text)
        self.assertNotIn("steps_failed", text)
        self.assertNotIn("skipped", text)

    async def test_the_response_model_carries_it(self):
        await self._conversation()
        rows, _, _ = view.list_messages(_ref(), limit=50)
        out = PaginatedMessagesResponse(messages=rows, has_more=False, next_cursor=None).messages
        self.assertEqual(out[-1].type, "plan")
        self.assertEqual(out[-1].detail["steps_completed"], 3)
        self.assertIsNone(out[0].detail, "an ordinary row has no detail")

    async def test_a_plan_row_pages_and_is_fetched_like_any_message(self):
        _, user, answer, plan = await self._conversation()
        page, has_more, cursor = view.list_messages(_ref(), limit=2)
        self.assertEqual([r.id for r in page], [answer, plan])
        self.assertTrue(has_more)
        older, _, _ = view.list_messages(_ref(), limit=10, before_id=cursor)
        self.assertEqual(older[-1].type, "approval")
        self.assertEqual(view.get_message(_ref(), plan).type, "plan")

    async def test_a_cut_takes_the_plan_row_with_its_turn(self):
        w, user, answer, plan = await self._conversation()
        removed = await view.truncate_from(_ref(), user)
        self.assertEqual(removed, 4, "the user message, the decision, the answer and the plan row")
        self.assertEqual(view.all_messages(_ref(), with_notices=True), [])
        self.assertIsNone(view.get_message(_ref(), plan))

    async def test_a_plan_that_never_closed_has_no_row(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        await w.event("plan", {"event": "executing", "goal": "g", "steps": [{"index": 0, "title": "a", "status": "running"}]})
        self.assertEqual([r.type for r in view.all_messages(_ref(), with_notices=True)], [None])

    async def test_the_default_message_list_for_readers_has_no_plan_row(self):
        await self._conversation()
        self.assertEqual([r.type for r in view.all_messages(_ref())], [None, "text"])
        self.assertEqual([r.role for r in view.conversation_messages(_ref())], ["user", "assistant"])


class TestApprovalRows(unittest.IsolatedAsyncioTestCase):
    async def test_a_tool_approval_is_one_row_between_the_call_and_its_result(self):
        w = RecordWriter.for_conversation("u1", "c1")
        ids = await _round_with_gate(w, approved=True)
        rows = view.all_messages(_ref(), with_notices=True)
        self.assertEqual([r.type for r in rows], [None, "tool_call", "approval", "tool_result", "text"],
                         "the opening of the gate is not a row; the decision is")
        row = rows[2]
        self.assertEqual((row.id, row.tool_call_id, row.content), (ids["gate"], "call-1", "Approved: write_file"))
        self.assertEqual({k: row.detail[k] for k in ("gate", "decision", "call_id", "tool_name", "scope", "authority", "args_preview")},
                         {"gate": "tool_approval", "decision": "approved", "call_id": "call-1", "tool_name": "write_file",
                          "scope": "once", "authority": "mutating", "args_preview": "path=a.txt"})

    async def test_denied_and_timed_out_are_told_apart(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.event("gate", {"gate": "tool_approval", "event": "resolved", "tool_name": "shell", "approved": False, "timed_out": False})
        await w.event("gate", {"gate": "tool_approval", "event": "resolved", "tool_name": "shell", "approved": False, "timed_out": True})
        rows = view.all_messages(_ref(), with_notices=True)
        self.assertEqual([(r.detail["decision"], r.content) for r in rows],
                         [("denied", "Denied: shell"), ("timed_out", "Approval timed out: shell")])

    async def test_an_older_gate_record_without_the_preview_still_gives_a_row(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.event("gate", {"gate": "tool_approval", "event": "resolved", "call_id": "c", "tool_name": "x", "scope": "once",
                               "approved": True, "timed_out": False, "approval_token": "t"})
        row = view.all_messages(_ref(), with_notices=True)[0]
        self.assertEqual((row.detail["decision"], row.detail["args_preview"], row.detail["authority"]), ("approved", None, None))

    async def test_the_step_limit_decisions(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.event("gate", {"gate": "step_extension", "event": "requested", "steps_used": 8, "max_steps": 8})
        await w.event("gate", {"gate": "step_extension", "event": "resolved", "continue": True, "timed_out": False})
        await w.event("gate", {"gate": "step_extension", "event": "resolved", "continue": False, "timed_out": False})
        await w.event("gate", {"gate": "step_extension", "event": "resolved", "continue": False, "timed_out": True})
        rows = view.all_messages(_ref(), with_notices=True)
        self.assertEqual([(r.detail["gate"], r.detail["decision"]) for r in rows],
                         [("step_extension", "continued"), ("step_extension", "stopped"), ("step_extension", "timed_out")])
        self.assertEqual([r.content for r in rows], ["Allowed more steps", "Stopped at the step limit",
                                                     "Step limit prompt timed out; stopped"])

    async def test_the_plan_decisions(self):
        w = RecordWriter.for_conversation("u1", "c1")
        for decision, reason, timed_out in (("approve", None, False), ("edit", None, False), ("reject", "too risky", False),
                                            ("reject", None, True)):
            await w.event("plan", {"event": "decided", "decision": decision, "plan": None, "reason": reason, "timed_out": timed_out})
        rows = view.all_messages(_ref(), with_notices=True)
        self.assertEqual([(r.detail["gate"], r.detail["decision"]) for r in rows],
                         [("plan_approval", "approved"), ("plan_approval", "edited"), ("plan_approval", "rejected"),
                          ("plan_approval", "timed_out")])
        self.assertEqual([r.content for r in rows], ["Plan approved", "Plan edited and approved", "Plan rejected: too risky",
                                                     "Plan approval timed out"])

    async def test_an_unknown_gate_is_no_row(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.event("gate", {"gate": "something_new", "event": "resolved"})
        self.assertEqual(view.all_messages(_ref(), with_notices=True), [])


class TestErrorRow(unittest.IsolatedAsyncioTestCase):
    async def test_the_error_that_ended_a_run_is_a_row_with_its_message(self):
        w = RecordWriter.for_conversation("u1", "c1")
        user = await w.user_message("hi")
        err = await w.event("error", {"message": "Insufficient balance", "error_type": "auth", "provider": "deepseek"})
        rows = view.all_messages(_ref(), with_notices=True)
        self.assertEqual([r.type for r in rows], [None, "error"])
        self.assertEqual((rows[1].id, rows[1].content, rows[1].detail["error_type"], rows[1].detail["provider"]),
                         (err, "Insufficient balance", "auth", "deepseek"))

    async def test_the_model_never_reads_an_error_back(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("first")
        await w.event("error", {"message": "SECRET-PROVIDER-FAILURE", "error_type": "x"})
        await w.event("plan", _final_plan())
        await w.user_message("second")
        built = (await _build_history(w)).messages
        self.assertEqual([m["role"] for m in built if m["role"] != "user" or "plan" not in str(m["content"])][:1], ["user"])
        self.assertNotIn("SECRET-PROVIDER-FAILURE", str(built))

    async def test_record_error_writes_one_best_effort_record(self):
        from core.record import context as record_context
        execution = SimpleNamespace(user_id="u1", conversation_id="c1", execution_id="e1")
        await record_context.record_error(execution, "boom", error_type="rate_limit", provider="groq")
        rec = [r for r in RecordWriter.for_conversation("u1", "c1").records() if r["kind"] == "error"][0]
        self.assertEqual((rec["canon"]["message"], rec["canon"]["error_type"], rec["canon"]["provider"], rec["canon"]["execution_id"]),
                         ("boom", "rate_limit", "groq", "e1"))
        self.assertEqual(view.all_messages(_ref(), with_notices=True)[-1].detail["execution_id"], "e1")
        await record_context.record_error(SimpleNamespace(user_id="u1", conversation_id=None, execution_id="e"), "x")   # no conversation: nothing, no raise
        await record_context.record_error(object(), "x")

    async def test_a_very_long_message_is_cut(self):
        from core.record import context as record_context
        await record_context.record_error(SimpleNamespace(user_id="u1", conversation_id="c1", execution_id="e1"), "x" * 5000)
        rec = [r for r in RecordWriter.for_conversation("u1", "c1").records() if r["kind"] == "error"][0]
        self.assertEqual(len(rec["canon"]["message"]), 2000)


def _client(blpop_result):
    client = AsyncMock()
    client.blpop = AsyncMock(return_value=blpop_result)
    return client


class TestWritersPutThemOnTheRecord(unittest.IsolatedAsyncioTestCase):
    """The writers: what the gate and the closing plan record carry, and that both runners record the failure that ended a run."""

    def _errors(self):
        return [r["canon"] for r in RecordWriter.for_conversation("u1", "c1").records() if r["kind"] == "error"]

    async def test_the_closing_tool_approval_record_says_what_the_user_was_asked(self):
        from core.execution.models import ExecutionStatus
        from core.tools.approval import gate_approval
        execution = SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1", status=ExecutionStatus.RUNNING,
                                    cancel_token=None)
        with patch("core.tools.approval.redis_execution_registry.connect", new=AsyncMock(return_value=_client(["k", b"0"]))), \
             patch("core.tools.approval.redis_execution_registry.mark_execution_awaiting_approval", new=AsyncMock()), \
             patch("core.tools.approval.redis_execution_registry.mark_execution_resumed", new=AsyncMock()), \
             patch("core.tools.approval.redis_execution_registry.mark_execution_cancelled", new=AsyncMock()), \
             patch("core.tools.approval._push_approval_event_to_stream", new=AsyncMock()), \
             patch("core.tools.approval.ExecutionStateMachine.assert_transition_allowed"), \
             patch("core.tools.approval.event_bus.publish"):
            await gate_approval(execution=execution, call_id="call-7", tool_name="write_file", authority="mutating",
                                arguments={"path": "a.txt"}, timeout_seconds=1)
        row = [r for r in view.all_messages(_ref(), with_notices=True) if r.type == "approval"][0]
        self.assertEqual((row.detail["tool_name"], row.detail["authority"], row.detail["call_id"]), ("write_file", "mutating", "call-7"))
        self.assertIn("a.txt", row.detail["args_preview"])
        self.assertEqual(row.detail["execution_id"], "e1")

    async def test_the_closing_plan_record_carries_the_replan_count_the_live_view_showed(self):
        from core.execution import pev_runner
        execution = SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1", plan_replans=2)
        row = SimpleNamespace(goal="g", success_criteria=["c"], status="completed",
                              steps=[{"index": 0, "title": "a", "status": "completed"}])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=MagicMock())
        cm.__aexit__ = AsyncMock(return_value=False)
        with patch.object(pev_runner, "AsyncSessionLocal", return_value=cm), \
             patch.object(pev_runner.PlanRepo, "get_by_execution", new=AsyncMock(return_value=row)):
            await pev_runner._record_final_plan(execution)
        plan_row = [r for r in view.all_messages(_ref(), with_notices=True) if r.type == "plan"][0]
        self.assertEqual((plan_row.detail["replans"], plan_row.content), (2, "Plan completed: 1 of 1 steps, 2 replans"))

    async def test_the_closing_plan_record_carries_the_goal_check_and_a_reload_shows_it(self):
        from core.execution import pev_runner
        execution = SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1", plan_replans=0)
        results = [{"criterion": "calc_app.py has add and multiply", "met": None, "evidence": "no file contents recorded"}]
        row = SimpleNamespace(goal="g", success_criteria=["c"], status="completed", steps=[{"index": 0, "title": "a", "status": "completed"}],
                              goal_verdict="pending", goal_verification_message="I have no evidence the functions exist.",
                              goal_criteria_results=results)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=MagicMock())
        cm.__aexit__ = AsyncMock(return_value=False)
        with patch.object(pev_runner, "AsyncSessionLocal", return_value=cm),              patch.object(pev_runner.PlanRepo, "get_by_execution", new=AsyncMock(return_value=row)):
            await pev_runner._record_final_plan(execution)
        detail = [r for r in view.all_messages(_ref(), with_notices=True) if r.type == "plan"][0].detail
        self.assertEqual(detail["goal_verdict"], "pending")
        self.assertEqual(detail["goal_verification_message"], "I have no evidence the functions exist.")
        self.assertEqual(detail["goal_criteria_results"], results)

    async def test_a_plan_whose_goal_was_never_checked_has_no_verdict(self):
        from core.execution import pev_runner
        execution = SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1")
        row = SimpleNamespace(goal="g", success_criteria=[], status="failed", steps=[], goal_verdict=None,
                              goal_verification_message=None, goal_criteria_results=None)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=MagicMock())
        cm.__aexit__ = AsyncMock(return_value=False)
        with patch.object(pev_runner, "AsyncSessionLocal", return_value=cm),              patch.object(pev_runner.PlanRepo, "get_by_execution", new=AsyncMock(return_value=row)):
            await pev_runner._record_final_plan(execution)
        detail = [r for r in view.all_messages(_ref(), with_notices=True) if r.type == "plan"][0].detail
        self.assertEqual((detail["goal_verdict"], detail["goal_verification_message"], detail["goal_criteria_results"]), (None, None, None))

    async def test_a_plan_record_from_before_the_check_still_reads(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        await w.event("plan", _final_plan())                                       # no goal_* keys at all
        detail = [r for r in view.all_messages(_ref(), with_notices=True) if r.type == "plan"][0].detail
        self.assertIsNone(detail["goal_verdict"])

    async def test_the_model_does_not_read_the_goal_check_back_from_the_plan_record(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        await w.event("plan", {**_final_plan(), "goal_verdict": "not_successful", "goal_verification_message": "SECRET-VERDICT-TEXT"})
        await w.model_call({"provider": "p", "model": "m", "text": "done"})
        await w.user_message("and now?")
        h = await _build_history(w)
        self.assertNotIn("SECRET-VERDICT-TEXT", json.dumps(h.messages, ensure_ascii=False) + h.system_block())

    async def test_a_plan_that_was_never_revised_says_zero(self):
        from core.execution import pev_runner
        execution = SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1")   # no counter set
        row = SimpleNamespace(goal="g", success_criteria=[], status="completed", steps=[])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=MagicMock())
        cm.__aexit__ = AsyncMock(return_value=False)
        with patch.object(pev_runner, "AsyncSessionLocal", return_value=cm), \
             patch.object(pev_runner.PlanRepo, "get_by_execution", new=AsyncMock(return_value=row)):
            await pev_runner._record_final_plan(execution)
        self.assertEqual([r.detail["replans"] for r in view.all_messages(_ref(), with_notices=True)], [0])

    def _execution(self):
        from core.execution.models import ConversationExecution, ExecutionStatus
        return ConversationExecution(execution_id="e1", conversation_id="c1", user_id="u1", session_id="s1",
                                     status=ExecutionStatus.PENDING, buffer=None)

    async def _run_react(self, agent):
        import contextlib
        import core.execution.runner as mod
        from core.broker import local_broker as _local_broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        execution = self._execution()
        blackboard = MagicMock()
        blackboard.delete = AsyncMock()
        with contextlib.ExitStack() as stack:
            for n in ("mark_execution_running", "update_execution", "heartbeat", "connect", "mark_execution_failed"):
                stack.enter_context(patch.object(mod.redis_execution_registry, n, new=AsyncMock()))
            stack.enter_context(patch.object(_local_broker, "get_shadow_buffer", return_value=LocalShadowBuffer()))
            stack.enter_context(patch.object(mod, "ExecutionBlackboard", return_value=blackboard))
            stack.enter_context(patch.object(mod.ExecutionStateMachine, "assert_transition_allowed"))
            stack.enter_context(patch.object(mod.event_bus, "publish"))
            await mod.run_execution(execution=execution, agent=agent, messages=[{"role": "user", "content": "x"}],
                                    finalizer=AsyncMock())
        return execution

    async def test_the_react_runner_records_the_error_that_ended_the_run(self):
        from core.types import ErrorChunk

        class Agent:
            async def call(self, messages, stream=True):
                yield ErrorChunk(message="Insufficient balance", provider="deepseek", error_type="auth")

        execution = await self._run_react(Agent())
        self.assertEqual(execution.status.value, "failed")
        self.assertEqual([(e["message"], e["error_type"], e["provider"], e["execution_id"]) for e in self._errors()],
                         [("Insufficient balance", "auth", "deepseek", "e1")])

    async def test_the_react_runner_records_an_exception_that_failed_the_run(self):
        class Agent:
            async def call(self, messages, stream=True):
                raise RuntimeError("the engine broke")
                yield  # pragma: no cover

        await self._run_react(Agent())
        self.assertEqual([(e["message"], e["error_type"]) for e in self._errors()], [("the engine broke", "RuntimeError")])

    async def test_a_run_that_ends_well_records_no_error(self):
        from core.types import TextChunk

        class Agent:
            async def call(self, messages, stream=True):
                yield TextChunk(content="fine")

        await self._run_react(Agent())
        self.assertEqual(self._errors(), [])

    async def _run_pev(self, stream):
        import contextlib
        import core.execution.pev_runner as mod
        from core.broker import local_broker as _local_broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        execution = self._execution()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(mod, "_pev_stream", new=stream))
            stack.enter_context(patch.object(mod, "get_user_session", return_value={"require_plan_approval": False}))
            for n in ("mark_execution_planning", "update_execution", "mark_execution_running", "heartbeat", "connect",
                      "mark_execution_failed"):
                stack.enter_context(patch.object(mod.redis_execution_registry, n, new=AsyncMock()))
            stack.enter_context(patch.object(_local_broker, "get_shadow_buffer", return_value=LocalShadowBuffer()))
            stack.enter_context(patch.object(mod.ExecutionStateMachine, "assert_transition_allowed"))
            stack.enter_context(patch.object(mod.event_bus, "publish"))
            await mod.run_pev_execution(execution=execution, agent=MagicMock(), messages=[{"role": "user", "content": "x"}],
                                        finalizer=AsyncMock())
        return execution

    async def test_the_plan_runner_records_the_error_that_ended_the_run(self):
        from core.types import ErrorChunk

        async def stream(**kwargs):
            yield ErrorChunk(message="provider down", provider="groq", error_type="unavailable")

        execution = await self._run_pev(stream)
        self.assertEqual(execution.status.value, "failed")
        self.assertEqual([(e["message"], e["error_type"], e["provider"]) for e in self._errors()], [("provider down", "unavailable", "groq")])

    async def test_the_plan_runner_records_an_error_even_when_some_text_came_first(self):
        from core.types import ErrorChunk, TextChunk

        async def stream(**kwargs):
            yield TextChunk(content="partial work")
            yield ErrorChunk(message="late failure", provider="groq", error_type="timeout")

        await self._run_pev(stream)
        self.assertEqual([e["message"] for e in self._errors()], ["late failure"])

    async def test_the_plan_runner_records_an_exception(self):
        async def stream(**kwargs):
            raise ValueError("bad plan state")
            yield  # pragma: no cover

        await self._run_pev(stream)
        self.assertEqual([(e["message"], e["error_type"]) for e in self._errors()], [("bad plan state", "ValueError")])

    async def test_the_plan_runner_records_no_error_for_a_clean_run(self):
        from core.types import TextChunk

        async def stream(**kwargs):
            yield TextChunk(content="done")

        await self._run_pev(stream)
        self.assertEqual(self._errors(), [])


class TestReadersNeverSeeNotices(unittest.IsolatedAsyncioTestCase):
    async def test_messages_for_reader_has_only_the_conversations_words(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _round_with_gate(w)
        await w.event("plan", _final_plan())
        await w.event("error", {"message": "boom"})
        from core.record.readers import messages_for_reader
        with patch("core.db.session.AsyncSessionLocal"):
            db = MagicMock()
            db.get = AsyncMock(return_value=SimpleNamespace(project_id=None))
            rows = await messages_for_reader("u1", "c1", db=db)
        self.assertTrue(rows)
        self.assertTrue(all(r.type not in ("plan", "approval", "error") for r in rows))

    async def test_the_export_includes_them(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _round_with_gate(w)
        await w.event("plan", _final_plan())
        await w.event("error", {"message": "boom"})
        types = [r.type for r in view.all_messages(_ref(), with_notices=True)]
        self.assertEqual(types, [None, "tool_call", "approval", "tool_result", "text", "plan", "error"])


class TestHistoryWithAGateInTheRound(unittest.IsolatedAsyncioTestCase):
    """A call that needed approval has the gate's records between it and its result. The model must still get the result."""

    async def test_the_result_of_an_approved_call_reaches_the_model(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _round_with_gate(w, approved=True)
        out = await _build(w)
        tool = [m for m in out if m.get("role") == "tool"]
        self.assertEqual(len(tool), 1)
        self.assertIn("written", str(tool[0]["content"]))
        self.assertNotIn("no result", str(tool[0]["content"]).lower())

    async def test_the_answer_after_the_round_is_still_there_once(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await _round_with_gate(w, approved=True)
        out = await _build(w)
        self.assertEqual([m["content"] for m in out if m.get("role") == "assistant" and not m.get("tool_calls")], ["done"])

    async def test_a_background_call_between_the_call_and_its_result_does_not_hide_it(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        tc = _call("call-9", "read_file")
        await w.model_call({"provider": "p", "model": "m", "text": "", "tool_calls": [{"id": "call-9", "name": "read_file", "arguments": {}}]})
        await w.background_call(purpose="title_generator", provider="p", model="m", text="a title")
        await w.tool_results([tc], [(tc, {"ok": True, "result": {"content": "BODY"}})])
        out = await _build(w)
        self.assertIn("BODY", str([m for m in out if m.get("role") == "tool"]))


async def _build(w):
    """The messages the model would get for this conversation, through the real builder."""
    return (await _build_history(w)).messages


if __name__ == "__main__":
    unittest.main()
