# tests/test_pev_step_error_unit.py
"""
A plan step whose model call ends in an error.

Before, the plan loop collected only text and tool chunks: the step went to verification with empty or partial output,
the verifier never learned why, and the plan went on calling a provider that could not answer. Now the verifier and the
later steps are told, and the plan ends when going on cannot help (a refused key or unknown model, too many errored
steps in a row, or a last step with nothing to show).

Drives the real _pev_stream() / run_pev_execution() with the planner, verifiers and database stubbed.

Run with:
    pytest tests/test_pev_step_error_unit.py -v
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.execution.models import ExecutionStatus
from core.execution.plan_verifier import PlanVerificationResult
from core.execution.verifier import VerificationResult
from core.types import ErrorChunk, StepProgressChunk, TextChunk

PASS, FAIL, BROKEN = "pass", "fail", "broken"          # what the step verifier says


def _error(error_type="provider_down", message="the provider is down"):
    return ErrorChunk(message=message, provider="p", error_type=error_type)


def _plan(count):
    return {"goal": "g", "success_criteria": ["c"],
            "steps": [{"index": i, "title": f"step {i + 1}", "description": "d", "status": "pending"} for i in range(count)]}


class _Agent:
    def __init__(self, *scripts):
        self.scripts, self.calls = list(scripts), 0

    async def call(self, messages, stream=True):
        self.calls += 1
        for chunk in self.scripts[min(self.calls, len(self.scripts)) - 1]:
            yield chunk


class _Stubs:
    def __init__(self, plan, verdicts):
        self.verified, self.verdicts = [], list(verdicts)
        self.repo = MagicMock()
        for name in ("create", "update_steps", "update_status", "update_goal_verification"):
            setattr(self.repo, name, AsyncMock())
        self.generate = AsyncMock(return_value=plan)
        # as many new steps as were left, so the plan keeps its length
        self.replan = AsyncMock(side_effect=lambda **kw: _plan(len(kw["remaining_steps"]))["steps"])
        self.verify_plan = AsyncMock(return_value=PlanVerificationResult(verdict="success", message=""))

    async def verify(self, **kwargs):
        self.verified.append(kwargs)
        verdict = self.verdicts.pop(0) if self.verdicts else FAIL
        return VerificationResult(passed=verdict == PASS, summary="s", issues=None if verdict == PASS else "i",
                                  infra_error=verdict == BROKEN)

    def patches(self):
        from core.execution import pev_runner
        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=MagicMock())
        session.__aexit__ = AsyncMock(return_value=False)
        return [
            patch.object(pev_runner.planner_engine, "generate", new=self.generate),
            patch.object(pev_runner.planner_engine, "replan", new=self.replan),
            patch.object(pev_runner.verifier_engine, "verify", new=self.verify),
            patch.object(pev_runner.plan_verifier_engine, "verify_plan", new=self.verify_plan),
            patch.object(pev_runner, "PlanRepo", self.repo),
            patch.object(pev_runner, "AsyncSessionLocal", return_value=session),
        ]


async def _drive(agent, stubs):
    from core.execution import pev_runner
    execution = MagicMock(execution_id="e1", conversation_id="c1")
    execution.cancel_token = MagicMock(cancelled=False)
    execution.final_answer_override = None
    execution.status = ExecutionStatus.RUNNING
    patches = stubs.patches()
    for p in patches:
        p.start()
    try:
        chunks = [c async for c in pev_runner._pev_stream(
            execution=execution, agent=agent, base_messages=[{"role": "user", "content": "do it"}],
            user_id="u", require_plan_approval=False)]
    finally:
        for p in reversed(patches):
            p.stop()
    return chunks, execution


def _progress(chunks, status):
    return [c for c in chunks if isinstance(c, StepProgressChunk) and c.step_status == status]


class TestTheVerifierIsTold(unittest.IsolatedAsyncioTestCase):

    async def test_the_reason_reaches_the_verifier_the_screen_and_not_the_answer(self):
        agent = _Agent([TextChunk(content="half"), _error(message="stream died")], [TextChunk(content="all done")])
        stubs = _Stubs(_plan(2), [FAIL, PASS, PASS])
        chunks, execution = await _drive(agent, stubs)

        told = stubs.verified[0]["execution_output"]
        self.assertIn("ended with an error", told)
        self.assertIn("stream died", told)
        self.assertIn("half", told)
        self.assertIn("stream died", _progress(chunks, "verifying")[0].error_detail)
        stubs.replan.assert_awaited_once()                                # a first failure gets a way round it
        self.assertEqual(execution.final_answer_override, "all done")
        self.assertEqual(len([c for c in chunks if isinstance(c, ErrorChunk)]), 1)

    async def test_the_note_never_becomes_part_of_the_answer(self):
        agent = _Agent([TextChunk(content="partial answer"), _error()])
        _, execution = await _drive(agent, _Stubs(_plan(1), [FAIL]))
        self.assertEqual(execution.final_answer_override, "partial answer")

    async def test_a_broken_verifier_does_not_mark_an_errored_step_completed(self):
        agent = _Agent([_error()], [TextChunk(content="ok")])
        chunks, _ = await _drive(agent, _Stubs(_plan(2), [BROKEN, PASS, PASS]))
        self.assertEqual(_progress(chunks, "completed")[0].step_index, 1)
        self.assertEqual(_progress(chunks, "failed")[0].step_index, 0)

    async def test_a_cancelled_error_is_not_a_step_error(self):
        agent = _Agent([TextChunk(content="x"), _error("cancelled", "cancelled")])
        stubs = _Stubs(_plan(1), [PASS])
        await _drive(agent, stubs)
        self.assertNotIn("ended with an error", stubs.verified[0]["execution_output"])


class TestThePlanEnds(unittest.IsolatedAsyncioTestCase):

    def assert_stopped(self, chunks, execution, stubs, *, skipped):
        done = _progress(chunks, "plan_complete")[0]
        self.assertEqual((done.goal_verdict, done.steps_skipped), ("not_successful", skipped))
        self.assertIn("The plan stopped", done.goal_verification_message)
        self.assertEqual(len(_progress(chunks, "skipped")), skipped)
        self.assertEqual(stubs.repo.update_steps.await_args.kwargs["status"], "failed")
        stubs.verify_plan.assert_not_awaited()                              # no further model call
        self.assertIsNone(execution.final_answer_override)

    async def test_two_errored_steps_in_a_row(self):
        agent = _Agent([_error()])                                          # every call fails, for ever
        stubs = _Stubs(_plan(10), [])
        chunks, execution = await _drive(agent, stubs)
        self.assertEqual(agent.calls, 2)
        self.assertEqual(stubs.replan.await_count, 1)
        self.assert_stopped(chunks, execution, stubs, skipped=8)

    async def test_the_setting_changes_how_many(self):
        agent = _Agent([_error()])
        with patch("core.execution.pev_runner.PEV_MAX_CONSECUTIVE_STEP_ERRORS", 3):
            await _drive(agent, _Stubs(_plan(10), []))
        self.assertEqual(agent.calls, 3)

    async def test_a_refused_key_or_unknown_model_ends_it_at_once(self):
        for error_type in ("auth", "invalid_model"):
            with self.subTest(error_type=error_type):
                agent = _Agent([_error(error_type, "no")])
                stubs = _Stubs(_plan(3), [FAIL])
                chunks, execution = await _drive(agent, stubs)
                self.assertEqual(agent.calls, 1)
                stubs.replan.assert_not_awaited()
                self.assert_stopped(chunks, execution, stubs, skipped=2)

    async def test_a_last_step_that_failed_with_nothing_to_show(self):
        agent = _Agent([_error()])
        stubs = _Stubs(_plan(1), [FAIL])
        chunks, execution = await _drive(agent, stubs)
        self.assert_stopped(chunks, execution, stubs, skipped=0)

    async def test_a_step_that_passed_despite_an_error_resets_the_count(self):
        agent = _Agent([_error()], [_error()], [_error()], [TextChunk(content="end")])
        stubs = _Stubs(_plan(4), [FAIL, PASS, FAIL, PASS])
        chunks, _ = await _drive(agent, stubs)
        self.assertEqual(agent.calls, 4)
        stubs.verify_plan.assert_awaited_once()

    async def test_a_clean_step_between_errors_resets_the_count(self):
        for between in (PASS, BROKEN):
            with self.subTest(between=between):
                agent = _Agent([_error()], [TextChunk(content="fine")], [_error()], [TextChunk(content="end")])
                stubs = _Stubs(_plan(4), [FAIL, between, FAIL, PASS])
                await _drive(agent, stubs)
                self.assertEqual(agent.calls, 4)


class TestTheRunStatus(unittest.IsolatedAsyncioTestCase):
    """Through run_pev_execution: a plan stopped on an error with no text is FAILED, with the error as its reason."""

    async def test_failed_not_completed(self):
        from core.execution import pev_runner
        execution = SimpleNamespace(
            execution_id="exec-step-err", conversation_id="conv-step-err", user_id="step-err-user",
            status=ExecutionStatus.PENDING, cancel_token=SimpleNamespace(cancelled=False),
            parent_project_id=None, started_at=None, completed_at=None, error=None, buffer=None,
            final_answer_override=None, execution_mode="plan_execute",
        )
        registry = MagicMock()
        for name in ("mark_execution_planning", "update_execution", "mark_execution_running",
                     "mark_execution_failed", "mark_execution_finished", "heartbeat"):
            setattr(registry, name, AsyncMock())
        stubs = _Stubs(_plan(1), [FAIL])
        patches = stubs.patches() + [
            patch.object(pev_runner, "redis_execution_registry", registry),
            patch.object(pev_runner, "event_bus", MagicMock()),
            patch("core.events_publisher.publish_user_event", new=AsyncMock()),
        ]
        for p in patches:
            p.start()
        try:
            await pev_runner.run_pev_execution(
                execution=execution, agent=_Agent([_error(message="out of credit")]),
                messages=[{"role": "user", "content": "hi"}], finalizer=AsyncMock())
        finally:
            for p in reversed(patches):
                p.stop()
        self.assertEqual(execution.status, ExecutionStatus.FAILED)
        self.assertEqual(execution.error, {"message": "out of credit"})


if __name__ == "__main__":
    unittest.main()
