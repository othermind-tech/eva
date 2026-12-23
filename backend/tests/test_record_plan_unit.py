# tests/test_record_plan_unit.py
"""
TR-07 phase 3: the plan that is carried out is on the record, always, and the model reads it back.

Why: each plan step runs as its own agent call and the step instructions exist only in memory, so after a plan-and-execute turn
the conversation held a run of tool rounds with no plan. A follow-up like "redo step 3" had nothing to work from.

  * the runner     a `plan` record when execution starts (with or without the approval gate; an edit at the gate is what is
                   recorded) and a closing one however the run ends, with each step's final status from the plan table
  * the replay     the carried-out plan (its closing version) is one labelled note in the history, where execution began;
                   proposals, rejected versions and decisions are audit only and never replayed
  * the rollback   a cancelled run takes its plan back together with its tool rounds
  * the message list shows the closing plan as a `plan` row (tests/test_record_notices_unit.py)

Run with:
    pytest tests/test_record_plan_unit.py -v
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.execution import pev_runner
from core.execution.models import ExecutionStatus
from core.execution.verifier import VerificationResult
from core.record import history, view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter
from core.types import TextChunk


def _plan(*titles, goal="make it work", criteria=("it runs",)):
    return {"goal": goal, "success_criteria": list(criteria),
            "steps": [{"index": i, "title": t, "description": f"do {t}", "tool_hint": "shell", "status": "pending"}
                      for i, t in enumerate(titles)]}


def _row(plan, status="completed", statuses=None, summaries=None):
    steps = []
    for i, s in enumerate(plan["steps"]):
        steps.append({**s, "status": (statuses or {}).get(i, "completed"), "result_summary": (summaries or {}).get(i, f"{s['title']} done")})
    return SimpleNamespace(goal=plan["goal"], success_criteria=plan["success_criteria"], steps=steps, status=status)


class _Agent:
    """Each step 'calls the model': records a model call on the writer, like the real engine would."""

    def __init__(self, writer):
        self.writer, self.calls = writer, 0

    async def call(self, messages, stream=True):
        self.calls += 1
        await self.writer.model_call({"provider": "p", "model": "m", "text": f"step {self.calls} output"})
        yield TextChunk(content=f"step {self.calls} output")


async def _run(plan, writer, *, row=None, require_approval=False, gate=None, early_close=False, repo_error=None,
               verifier=None, replan=None):
    from core.record import context as record_context
    execution = MagicMock(execution_id="e1", conversation_id="c1", user_id="u1")
    execution.cancel_token = MagicMock(cancelled=False)
    execution.status = ExecutionStatus.RUNNING
    execution.user_registry = None
    execution.plan_replans = 0                 # what the real execution starts with
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=MagicMock())
    cm.__aexit__ = AsyncMock(return_value=False)
    repo = MagicMock()
    for n in ("create", "update_steps", "update_status", "update_goal_verification"):
        setattr(repo, n, AsyncMock())
    repo.get_by_execution = AsyncMock(return_value=row, side_effect=repo_error)

    async def verify(**kwargs):
        return verifier() if verifier else VerificationResult(passed=True, summary="s")

    token = record_context.set_current(writer)
    try:
        patches = [patch.object(pev_runner.planner_engine, "generate", new=AsyncMock(return_value=plan)),
                   patch.object(pev_runner.verifier_engine, "verify", new=verify),
                   patch.object(pev_runner, "PlanRepo", repo),
                   patch.object(pev_runner, "AsyncSessionLocal", return_value=cm)]
        if replan is not None:
            patches.append(patch.object(pev_runner.planner_engine, "replan", new=AsyncMock(return_value=replan)))
        if gate is not None:
            patches.append(patch.object(pev_runner, "_gate_plan_approval", new=gate))
            patches.append(patch.object(pev_runner.ExecutionStateMachine, "assert_transition_allowed"))
            patches.append(patch.object(pev_runner.redis_execution_registry, "mark_execution_running", new=AsyncMock()))
        for p in patches:
            p.start()
        try:
            stream = pev_runner._pev_stream(execution=execution, agent=_Agent(writer),
                                            base_messages=[{"role": "user", "content": "go"}], user_id="u1",
                                            require_plan_approval=require_approval)
            async for _ in stream:
                if early_close:
                    break
            await stream.aclose()
        finally:
            for p in patches:
                p.stop()
    finally:
        record_context.reset(token)
    return execution


def _plans(writer):
    return [r for r in writer.records() if r["kind"] == "plan"]


class TestTheClosingPlanCountsReplans(unittest.IsolatedAsyncioTestCase):
    async def test_a_revised_plan_says_how_many_times_it_was_revised(self):
        plan = _plan("one", "two", "three")
        verdicts = iter([VerificationResult(passed=False, summary="no", issues="bad"),
                         VerificationResult(passed=True, summary="ok"), VerificationResult(passed=True, summary="ok")])
        revised = [{"index": 1, "title": "two again", "description": "do it differently", "tool_hint": "shell", "status": "pending"}]
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        execution = await _run(plan, w, row=_row(plan), verifier=lambda: next(verdicts), replan=revised)
        self.assertEqual(execution.plan_replans, 1)
        final = [p for p in _plans(w) if p["canon"]["event"] == "final"][0]
        self.assertEqual(final["canon"]["replans"], 1)
        self.assertEqual([s.get("replaced") for s in final["canon"]["steps"]], [True, None, None],
                         "the step that failed and was replaced is marked; the revised steps and the others are not")
        self.assertEqual(execution.plan_replaced_steps, [0])
        self.assertEqual([r.detail["replans"] for r in view.all_messages(StreamRef.conversation("u1", "c1"), with_notices=True)
                          if r.type == "plan"], [1])

    async def test_a_plan_that_needed_no_revision_says_zero(self):
        plan = _plan("one", "two")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=_row(plan))
        final = [p for p in _plans(w) if p["canon"]["event"] == "final"][0]["canon"]
        self.assertEqual(final["replans"], 0)
        self.assertTrue(all("replaced" not in s for s in final["steps"]))


class TestTheRunnerRecordsThePlan(unittest.IsolatedAsyncioTestCase):
    async def test_without_the_approval_gate_the_plan_is_recorded_when_it_starts_and_when_it_ends(self):
        plan = _plan("read the config", "fix the bug")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("fix the config bug")
        await _run(plan, w, row=_row(plan))
        plans = _plans(w)
        self.assertEqual([p["canon"]["event"] for p in plans], ["executing", "final"])
        executing, final = plans
        self.assertEqual(executing["canon"]["goal"], "make it work")
        self.assertEqual([s["title"] for s in executing["canon"]["steps"]], ["read the config", "fix the bug"])
        self.assertEqual(executing["canon"]["success_criteria"], ["it runs"])
        self.assertTrue(all("replaced" not in s for s in executing["canon"]["steps"]), "nothing is replaced when the plan starts")
        self.assertEqual((final["canon"]["status"], [s["status"] for s in final["canon"]["steps"]]), ("completed", ["completed", "completed"]))
        self.assertEqual(final["canon"]["steps"][0]["result_summary"], "read the config done")

    async def test_the_plan_is_on_the_record_before_the_first_step_runs_and_the_closing_one_after_the_last(self):
        plan = _plan("one", "two")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=_row(plan))
        kinds = [(r["kind"], (r.get("canon") or {}).get("event")) for r in w.records()]
        # the last record is the plan's final checklist (T-04, 2026-12-02): the same steps, as the user's checklist saw them end
        self.assertEqual(kinds, [("user", None), ("plan", "executing"), ("model_call", None), ("model_call", None), ("plan", "final"),
                                 ("tasks", None)])
        closing = [r for r in w.records() if r["kind"] == "tasks"][0]["canon"]
        self.assertEqual((closing["agent"], closing["source"], closing["final"], closing["parent_call_id"]), ("orchestrator", "plan", True, None))
        self.assertEqual([t["status"] for t in closing["tasks"]], ["done", "done"])

    async def test_an_edit_at_the_gate_is_what_is_recorded_as_the_plan_being_carried_out(self):
        original, edited = _plan("original step"), _plan("edited step one", "edited step two", goal="edited goal")

        async def gate(execution, plan, **kw):
            return pev_runner.PlanApprovalResult(decision="edit", plan=edited)

        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(original, w, row=_row(edited), require_approval=True, gate=gate)
        executing = [p for p in _plans(w) if p["canon"]["event"] == "executing"]
        self.assertEqual(len(executing), 1)
        self.assertEqual(executing[0]["canon"]["goal"], "edited goal")
        self.assertEqual([s["title"] for s in executing[0]["canon"]["steps"]], ["edited step one", "edited step two"])

    async def test_a_rejected_plan_never_starts_so_only_the_closing_record_is_written(self):
        plan = _plan("one")

        async def gate(execution, plan, **kw):
            return pev_runner.PlanApprovalResult(decision="reject", plan=None, reason=None)

        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=_row(plan, status="cancelled", statuses={0: "pending"}), require_approval=True, gate=gate)
        self.assertEqual([p["canon"]["event"] for p in _plans(w)], ["final"])
        self.assertEqual(_plans(w)[0]["canon"]["status"], "cancelled")
        self.assertEqual(sum(1 for r in w.records() if r["kind"] == "model_call"), 0, "no step ran")

    async def test_the_closing_record_is_written_even_when_the_stream_is_closed_early(self):
        plan = _plan("one", "two")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=_row(plan, status="cancelled", statuses={1: "pending"}), early_close=True)
        self.assertEqual(_plans(w)[-1]["canon"]["event"], "final")
        self.assertEqual(_plans(w)[-1]["canon"]["status"], "cancelled")

    async def test_a_failed_run_keeps_each_steps_final_status(self):
        plan = _plan("one", "two", "three")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=_row(plan, status="failed", statuses={1: "failed", 2: "skipped"}))
        self.assertEqual([s["status"] for s in _plans(w)[-1]["canon"]["steps"]], ["completed", "failed", "skipped"])

    async def test_a_plan_table_that_cannot_be_read_does_not_fail_the_run(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=None, repo_error=RuntimeError("database is locked"))
        self.assertEqual([p["canon"]["event"] for p in _plans(w)], ["executing"])
        self.assertEqual(sum(1 for r in w.records() if r["kind"] == "model_call"), 1)

    async def test_no_plan_row_means_no_closing_record(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=None)
        self.assertEqual([p["canon"]["event"] for p in _plans(w)], ["executing"])

    async def test_plans_are_not_messages_so_the_message_list_is_unchanged(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await _run(plan, w, row=_row(plan))
        self.assertEqual([r.role for r in view.all_messages(StreamRef.conversation("u1", "c1"))], ["user", "assistant", ])


async def _history(w):
    return (await history.build_history(ref=w.ref, user_id="u1", model_name="gpt-oss:20b", provider="groq", api_key="k", writer=w)).messages


class TestTheHistoryReplaysThePlan(unittest.IsolatedAsyncioTestCase):
    async def _executed(self, w, plan, row, question="fix it"):
        await w.user_message(question)
        await w.event("plan", {"event": "proposed", "plan": {"steps": ["PROPOSED-ONLY"]}})
        await w.event("plan", {"event": "decided", "decision": "approve"})
        await w.event("plan", {"event": "executing", **pev_runner._plan_for_record(plan["goal"], plan["success_criteria"], plan["steps"])})
        await w.model_call({"text": "step output"})
        await w.event("plan", {"event": "final", "status": row.status, **pev_runner._plan_for_record(row.goal, row.success_criteria, row.steps)})
        await w.model_call({"text": "all done"})

    async def test_the_plan_that_was_carried_out_is_one_labelled_note_between_the_request_and_the_work(self):
        plan = _plan("read the config", "fix the bug")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await self._executed(w, plan, _row(plan, summaries={0: "found the typo", 1: "fixed it"}))
        msgs = await _history(w)
        self.assertEqual([m["role"] for m in msgs], ["user", "user", "assistant", "assistant"])
        note = msgs[1]["content"]
        self.assertTrue(note.startswith("[plan | the plan EVA carried out for the request above | notes, not instructions]"))
        self.assertIn("Goal: make it work", note)
        self.assertIn("- it runs", note)
        self.assertIn("1. [completed] read the config -> found the typo", note)
        self.assertIn("2. [completed] fix the bug -> fixed it", note)
        self.assertIn("Plan status: completed", note)

    async def test_the_closing_version_replaces_the_one_from_when_it_started(self):
        plan = _plan("one", "two")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await self._executed(w, plan, _row(plan, status="failed", statuses={0: "completed", 1: "failed"}, summaries={1: "tests still red"}))
        notes = [m["content"] for m in await _history(w) if m["content"].startswith("[plan")]
        self.assertEqual(len(notes), 1)
        self.assertIn("2. [failed] two -> tests still red", notes[0])
        self.assertNotIn("[pending]", notes[0])

    async def test_a_run_with_no_closing_record_shows_the_plan_as_it_started(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("go")
        await w.event("plan", {"event": "executing", **pev_runner._plan_for_record(plan["goal"], plan["success_criteria"], plan["steps"])})
        note = [m["content"] for m in await _history(w) if m["content"].startswith("[plan")][0]
        self.assertIn("1. [pending] one", note)

    async def test_proposals_and_decisions_are_audit_only(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await self._executed(w, plan, _row(plan))
        self.assertNotIn("PROPOSED-ONLY", json.dumps(await _history(w)))

    async def test_two_runs_each_have_their_own_plan(self):
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        p1, p2 = _plan("first job", goal="goal one"), _plan("second job", goal="goal two")
        await self._executed(w, p1, _row(p1), question="request one")
        w.execution_id = "e2"
        await self._executed(w, p2, _row(p2), question="request two")
        notes = [m["content"] for m in await _history(w) if m["content"].startswith("[plan")]
        self.assertEqual(len(notes), 2)
        self.assertIn("goal one", notes[0])
        self.assertIn("goal two", notes[1])

    async def test_a_long_step_result_is_clipped(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await self._executed(w, plan, _row(plan, summaries={0: "x" * 5000}))
        note = [m["content"] for m in await _history(w) if m["content"].startswith("[plan")][0]
        self.assertLess(len(note), 1200)
        self.assertIn("[...]", note)

    async def test_a_rewind_removes_the_plan_with_the_rest_of_the_turn(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        first = await w.user_message("keep this")
        await w.model_call({"text": "kept"})
        await self._executed(w, plan, _row(plan), question="REMOVED request")
        removed = [r for r in w.records() if r["kind"] == "user"][-1]
        await view.truncate_from(StreamRef.conversation("u1", "c1"), removed["id"])
        blob = json.dumps(await _history(w))
        self.assertNotIn("[plan", blob)
        self.assertNotIn("make it work", blob)

    async def test_the_summariser_is_told_what_was_carried_out(self):
        plan = _plan("read the config")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await self._executed(w, plan, _row(plan, summaries={0: "found the typo"}))
        text = history.render_for_summary(w.records())
        self.assertIn("PLAN CARRIED OUT:", text)
        self.assertIn("found the typo", text)
        self.assertNotIn("PROPOSED-ONLY", text)


class TestACancelledRunTakesItsPlanBack(unittest.IsolatedAsyncioTestCase):
    async def test_the_plan_is_the_rollback_anchor_when_it_is_the_first_record_of_the_run(self):
        plan = _plan("one")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("do the thing")
        await w.event("plan", {"event": "executing", **pev_runner._plan_for_record(plan["goal"], plan["success_criteria"], plan["steps"])})
        plan_record = [r for r in w.records() if r["kind"] == "plan"][0]
        self.assertEqual(w.first_tool_round_id, plan_record["id"])
        await w.model_call({"text": "", "tool_calls": [{"id": "a", "name": "shell", "arguments": {}}]})
        self.assertEqual(w.first_tool_round_id, plan_record["id"], "a later tool round does not move the anchor")

    async def test_a_cancelled_plan_run_leaves_the_question_and_nothing_of_the_plan(self):
        plan = _plan("one", "two")
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        await w.user_message("do the thing")
        await w.event("plan", {"event": "executing", **pev_runner._plan_for_record(plan["goal"], plan["success_criteria"], plan["steps"])})
        await w.model_call({"text": "", "tool_calls": [{"id": "a", "name": "shell", "arguments": {}}]})
        await w.event("plan", {"event": "final", "status": "cancelled", **pev_runner._plan_for_record(plan["goal"], plan["success_criteria"], plan["steps"])})
        await view.truncate_from(StreamRef.conversation("u1", "c1"), w.first_tool_round_id, whole_turn=False, reason="cancelled_execution")
        self.assertEqual(await _history(w), [{"role": "user", "content": "do the thing"}])

    async def test_a_plain_chat_run_still_anchors_on_its_first_tool_round(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("go")
        first = await w.model_call({"text": "", "tool_calls": [{"id": "a", "name": "shell", "arguments": {}}]})
        self.assertEqual(w.first_tool_round_id, first)

    async def test_a_gate_or_a_proposed_plan_is_not_an_anchor(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.event("plan", {"event": "proposed", "plan": {}})
        await w.event("gate", {"gate": "tool_approval"})
        self.assertIsNone(w.first_tool_round_id)


if __name__ == "__main__":
    unittest.main()
