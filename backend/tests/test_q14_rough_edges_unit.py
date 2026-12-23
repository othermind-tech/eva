# tests/test_q14_rough_edges_unit.py
"""
Q-14: two rough edges found by the 2026-11-30 live check.

(a) A cancel that lands after the worker accepted a job but before the runner's first move. The runner then tried to move a
    cancelled run to RUNNING / PLANNING, the state machine refused, and the worker logged "Worker failed while processing
    execution" (an ERROR with a traceback) and published an `execution.failed` event: a run the user cancelled showed up as
    "Execution failed" in the notification drawer, and woke any daemon subscribed to execution.failed. Now both runners return
    at once (the worker's finalizer still records the run as cancelled) and the worker does not report an error that happens
    after a run has already ended as a failure.

(c) GET /executions/{id}/metrics for a finished run whose detail was folded into the expenditure ledger (its conversation or
    daemon was deleted, or it is older than EVA_METRICS_RETENTION_DAYS) fell back to the in-memory snapshot and answered a
    completed run with zero tokens. Now it answers 410 with error_code execution_detail_not_kept, except in the few seconds after
    a run ends when a missing row only means the worker has not written it yet.

(b), the empty trace of a daemon run, was closed without a fix: nothing in the frontend calls /trace.

Run with:
    pytest tests/test_q14_rough_edges_unit.py -v
"""

from __future__ import annotations

import logging
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from core.db.expenditure import ExpenditureRepo
from core.db.models import ExecutionMetrics, User
from core.db.repository import DBRepo
from core.db.session import AsyncSessionLocal
from core.execution import execution_registry
from core.execution.models import CancellationToken, ConversationExecution, ExecutionStatus
from core.execution.redis_registry import redis_execution_registry
from core.execution.transitions import ended_before_start

S = ExecutionStatus


def run_object(status=S.PENDING, cancelled=False, mode_user="u1"):
    return ConversationExecution(execution_id=f"e-{uuid.uuid4().hex[:8]}", conversation_id="c1", user_id=mode_user, session_id="s",
                                 status=status, buffer=None, cancel_token=CancellationToken(cancelled=cancelled))


# ------------------------------------------------------------------------------------------------------------------ (a)

class TestEndedBeforeStart(unittest.TestCase):
    def test_a_finished_run_has_ended(self):
        for status in (S.COMPLETED, S.FAILED, S.CANCELLED, S.ABORTED):
            self.assertTrue(ended_before_start(run_object(status)), status)

    def test_a_pending_run_that_was_not_cancelled_has_not(self):
        self.assertFalse(ended_before_start(run_object(S.PENDING)))

    def test_a_pending_run_whose_cancel_flag_is_set_has_ended(self):
        self.assertTrue(ended_before_start(run_object(S.PENDING, cancelled=True)))

    def test_live_states_have_not_ended(self):
        for status in (S.RUNNING, S.PLANNING, S.AWAITING_APPROVAL, S.AWAITING_PLAN_APPROVAL, S.VERIFYING, S.AWAITING_STEP_EXTENSION):
            self.assertFalse(ended_before_start(run_object(status)), status)

    def test_an_object_without_a_cancel_token_does_not_crash_it(self):
        self.assertFalse(ended_before_start(SimpleNamespace(status=S.PENDING)))


class _Reached(Exception):
    """Raised by the first call after the guard, to prove the runner got past it."""


class TestTheRunnersDoNotStartACancelledRun(unittest.IsolatedAsyncioTestCase):
    async def run_pev(self, execution):
        from core.execution.pev_runner import run_pev_execution
        finalizer = AsyncMock()
        with patch("core.execution.pev_runner.redis_execution_registry.mark_execution_planning", new=AsyncMock(side_effect=_Reached)) as mark:
            try:
                await run_pev_execution(execution=execution, agent=MagicMock(), messages=[], finalizer=finalizer)
                reached = False
            except _Reached:
                reached = True
        return reached, mark, finalizer

    async def run_chat(self, execution):
        from core.execution.runner import run_execution
        finalizer = AsyncMock()
        with patch("core.execution.runner.redis_execution_registry.mark_execution_running", new=AsyncMock(side_effect=_Reached)) as mark:
            try:
                await run_execution(execution=execution, agent=MagicMock(), messages=[], finalizer=finalizer)
                reached = False
            except _Reached:
                reached = True
        return reached, mark, finalizer

    async def test_pev_returns_at_once_for_a_run_cancelled_before_it_started(self):
        execution = run_object(S.CANCELLED, cancelled=True)
        reached, mark, finalizer = await self.run_pev(execution)        # before the fix: IllegalStateTransition
        self.assertFalse(reached)
        mark.assert_not_awaited()
        finalizer.assert_not_awaited()
        self.assertEqual(execution.status, S.CANCELLED)

    async def test_the_conversational_runner_returns_at_once_too(self):
        execution = run_object(S.CANCELLED, cancelled=True)
        reached, mark, finalizer = await self.run_chat(execution)
        self.assertFalse(reached)
        mark.assert_not_awaited()
        finalizer.assert_not_awaited()
        self.assertEqual(execution.status, S.CANCELLED)

    async def test_a_cancel_flag_alone_is_enough(self):
        for runner in (self.run_pev, self.run_chat):
            reached, mark, _ = await runner(run_object(S.PENDING, cancelled=True))
            self.assertFalse(reached)
            mark.assert_not_awaited()

    async def test_an_aborted_run_is_not_started_either(self):
        reached, _, _ = await self.run_pev(run_object(S.ABORTED))
        self.assertFalse(reached)

    async def test_a_normal_run_still_starts(self):
        for runner in (self.run_pev, self.run_chat):
            reached, mark, _ = await runner(run_object(S.PENDING))
            self.assertTrue(reached, runner.__name__)
            mark.assert_awaited_once()


class TestTheWorkerDoesNotReportAnEndedRunAsFailed(unittest.IsolatedAsyncioTestCase):
    async def crash(self, broker_hash, broker_down=False):
        from core.execution.worker import ExecutionWorker
        worker = ExecutionWorker.__new__(ExecutionWorker)

        async def boom(execution_id):
            raise RuntimeError("something raised inside processing")
        client = AsyncMock()
        client.hgetall = AsyncMock(return_value=broker_hash)
        connect = AsyncMock(side_effect=Exception("broker down")) if broker_down else AsyncMock(return_value=client)
        with patch.object(worker, "_process_execution", new=boom), \
             patch("core.execution.worker.redis_execution_registry.connect", new=connect), \
             patch("core.execution.worker.redis_execution_registry.mark_execution_failed", new=AsyncMock()) as fail, \
             patch("core.execution.worker.publish_user_event", new=AsyncMock()) as event:
            with self.assertLogs("core.execution.worker", level="WARNING") as logs:
                await worker._safe_process_execution("exec-1")
        return fail, event, logs

    async def test_a_run_the_user_cancelled_is_not_reported_as_failed(self):
        fail, event, logs = await self.crash({"user_id": "u1", "status": "cancelled"})
        fail.assert_not_awaited()
        event.assert_not_awaited()
        self.assertTrue(all(r.levelno < logging.ERROR for r in logs.records), "no ERROR for a run that had already ended")
        self.assertIn("already ended (cancelled)", logs.output[0])

    async def test_the_same_for_aborted_completed_and_failed(self):
        for status in ("aborted", "completed", "failed"):
            fail, event, _ = await self.crash({"user_id": "u1", "status": status})
            fail.assert_not_awaited()
            event.assert_not_awaited()

    async def test_a_live_run_that_crashes_is_still_reported_as_failed(self):
        for status in ("pending", "running", "planning", "awaiting_approval", None):
            fail, event, logs = await self.crash({"user_id": "u1", **({"status": status} if status else {})})
            fail.assert_awaited_once()
            event.assert_awaited_once()
            self.assertEqual(event.await_args.kwargs["event"], "execution.failed")
            self.assertTrue(any(r.levelno == logging.ERROR for r in logs.records))

    async def test_when_the_broker_cannot_be_read_it_reports_as_before(self):
        from core.execution.worker import ExecutionWorker
        worker = ExecutionWorker.__new__(ExecutionWorker)

        async def boom(execution_id):
            raise RuntimeError("original crash")
        with patch.object(worker, "_process_execution", new=boom), \
             patch("core.execution.worker.redis_execution_registry.connect", new=AsyncMock(side_effect=Exception("down"))):
            await worker._safe_process_execution("exec-2")          # must not raise


class TestTheCancelRaceEndToEnd(unittest.IsolatedAsyncioTestCase):
    """The real broker and registry, the way the live check hit it: the worker's run object is attached, a cancel lands, the runner starts."""

    async def test_a_cancel_between_the_workers_pickup_and_the_runners_first_move(self):
        from core.execution.pev_runner import run_pev_execution
        conv = f"conv-{uuid.uuid4().hex[:6]}"
        record = await execution_registry.create_execution_record(conversation_id=conv, user_id="u-race", session_id="s",
                                                                  execution_mode="plan_execute", initial_message="plan something")
        worker_object = ConversationExecution(execution_id=record.execution_id, conversation_id=conv, user_id="u-race",
                                              session_id="s", status=S.PENDING, buffer=None)
        execution_registry.attach(worker_object)                              # the worker picked the job up ...
        self.assertTrue(await execution_registry.cancel_latest(conv))         # ... the user cancels ...
        self.assertEqual(worker_object.status, S.CANCELLED)
        finalizer = AsyncMock()
        await run_pev_execution(execution=worker_object, agent=MagicMock(), messages=[], finalizer=finalizer)   # ... the runner starts: no raise
        client = await redis_execution_registry.connect()
        self.assertEqual((await client.hgetall(f"execution:{record.execution_id}"))["status"], "cancelled")


# ------------------------------------------------------------------------------------------------------------------ (c)

class _MetricsCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user_id = f"q14-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user_id, email=f"{self.user_id}@test.local", username=self.user_id, password_hash="x"))
            await db.commit()
        async with AsyncSessionLocal() as db:
            self.conversation = (await DBRepo.create_conversation(db, user_id=self.user_id, title="t")).id

    async def finished_run(self, *, completed_ago_s=600, with_row=True, status="completed", conversation=None, completed_at=True):
        execution_id = f"e-{uuid.uuid4().hex[:10]}"
        conv = conversation or self.conversation
        client = await redis_execution_registry.connect()
        await redis_execution_registry.create_execution(execution_id=execution_id, convo_id=conv, session_id="s", user_id=self.user_id)
        fields = {"status": status}
        if completed_at:
            fields["completed_at"] = (datetime.now(timezone.utc) - timedelta(seconds=completed_ago_s)).isoformat()
        await client.hset(f"execution:{execution_id}", mapping=fields)
        if with_row:
            async with AsyncSessionLocal() as db:
                db.add(ExecutionMetrics(execution_id=execution_id, conversation_id=conv, user_id=self.user_id, status=status,
                                        provider_used="p", model_used="m", prompt_tokens=1234, completion_tokens=56,
                                        computed_cost_usd=0.01, created_at=datetime.now(timezone.utc) - timedelta(seconds=completed_ago_s + 5)))
                await db.commit()
        return execution_id

    async def metrics(self, execution_id, user_id=None):
        from api.executions import get_execution_metrics
        return await get_execution_metrics(execution_id, auth={"user_id": user_id or self.user_id})

    async def gone(self, execution_id):
        with self.assertRaises(HTTPException) as ctx:
            await self.metrics(execution_id)
        return ctx.exception


class TestMetricsOfAFinishedRun(_MetricsCase):
    async def test_a_run_with_its_row_answers_in_full(self):
        out = await self.metrics(await self.finished_run())
        self.assertEqual((out.status, out.prompt_tokens, out.completion_tokens, out.is_partial), ("completed", 1234, 56, False))

    async def test_a_run_whose_row_is_gone_is_410_with_an_error_code(self):
        err = await self.gone(await self.finished_run(with_row=False, completed_ago_s=600))
        self.assertEqual(err.status_code, 410)
        self.assertEqual(err.detail["error_code"], "execution_detail_not_kept")
        self.assertIn("still counted", err.detail["message"])

    async def test_for_the_few_seconds_after_a_run_ends_a_missing_row_is_the_flush_race_not_a_fold(self):
        out = await self.metrics(await self.finished_run(with_row=False, completed_ago_s=3))
        self.assertTrue(out.is_partial)                                       # the in-memory snapshot, as before

    async def test_the_grace_period_is_a_setting(self):
        run = await self.finished_run(with_row=False, completed_ago_s=20)
        with patch("api.executions.EXECUTION_METRICS_FLUSH_GRACE_SECONDS", 5):
            self.assertEqual((await self.gone(run)).status_code, 410)
        with patch("api.executions.EXECUTION_METRICS_FLUSH_GRACE_SECONDS", 120):
            self.assertTrue((await self.metrics(run)).is_partial)

    async def test_the_default_grace_is_thirty_seconds_and_named_in_settings(self):
        import config.settings as settings
        self.assertEqual(settings.EXECUTION_METRICS_FLUSH_GRACE_SECONDS, 30)

    async def test_a_run_with_no_completion_time_keeps_the_old_answer(self):
        out = await self.metrics(await self.finished_run(with_row=False, completed_at=False))
        self.assertTrue(out.is_partial)

    async def test_failed_cancelled_and_aborted_runs_follow_the_same_rule(self):
        for status in ("failed", "cancelled", "aborted"):
            self.assertEqual((await self.gone(await self.finished_run(with_row=False, status=status))).status_code, 410, status)
            self.assertEqual((await self.metrics(await self.finished_run(status=status))).status, status)

    async def test_pending_and_running_runs_still_answer_a_partial_snapshot(self):
        for status in ("pending", "running"):
            run = await self.finished_run(with_row=False, status=status, completed_at=False)
            out = await self.metrics(run)
            self.assertTrue(out.is_partial, status)

    async def test_unknown_and_foreign_runs_are_still_404_and_403(self):
        with self.assertRaises(HTTPException) as ctx:
            await self.metrics("no-such-execution")
        self.assertEqual(ctx.exception.status_code, 404)
        run = await self.finished_run()
        with self.assertRaises(HTTPException) as ctx:
            await self.metrics(run, user_id="someone-else")
        self.assertEqual(ctx.exception.status_code, 403)

    async def test_a_foreign_run_is_403_before_it_can_be_410(self):
        run = await self.finished_run(with_row=False)
        with self.assertRaises(HTTPException) as ctx:
            await self.metrics(run, user_id="someone-else")
        self.assertEqual(ctx.exception.status_code, 403)


class TestTheConsequenceOfAFold(_MetricsCase):
    """The real chain: the run answers in full, its conversation is deleted (DB-03 folds the detail), the endpoint says so."""

    async def test_deleting_the_conversation_turns_the_answer_from_full_to_410(self):
        run = await self.finished_run()
        self.assertEqual((await self.metrics(run)).prompt_tokens, 1234)
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, self.conversation)
        self.assertEqual((await self.gone(run)).detail["error_code"], "execution_detail_not_kept")

    async def test_the_spend_is_still_in_the_ledger_when_the_detail_is_gone(self):
        run = await self.finished_run()
        async with AsyncSessionLocal() as db:
            folded = await ExpenditureRepo.fold(db, ExecutionMetrics.execution_id == run)
            await db.commit()
            spend = await ExpenditureRepo.spend_by_kind(db, self.user_id)
        self.assertEqual(folded, 1)
        self.assertAlmostEqual(spend["llm"]["cost_usd"], 0.01)
        self.assertEqual((await self.gone(run)).status_code, 410)

    async def test_a_run_that_is_still_live_is_not_folded_so_its_row_stays(self):
        run = await self.finished_run(with_row=True, status="running", completed_at=False)
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, self.conversation)
            kept = await db.get(ExecutionMetrics, run)
        self.assertIsNotNone(kept)                                            # DB-03 folds finished runs only


class TestOverHttp(_MetricsCase):
    def test_the_route_documents_the_410(self):
        import api.executions as executions
        route = next(r for r in executions.router.routes if getattr(r, "path", "") == "/executions/{execution_id}/metrics")
        self.assertIn(410, route.responses)

    async def test_the_410_body_is_what_the_frontend_can_key_off(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api import executions as executions_api
        from core.auth.dependencies import get_current_auth
        run = await self.finished_run(with_row=False)
        app = FastAPI()
        app.include_router(executions_api.router)
        app.dependency_overrides[get_current_auth] = lambda: {"user_id": self.user_id, "session_id": "s"}
        with TestClient(app) as client:
            r = client.get(f"/executions/{run}/metrics")
        self.assertEqual(r.status_code, 410)
        self.assertEqual(r.json()["detail"]["error_code"], "execution_detail_not_kept")


if __name__ == "__main__":
    unittest.main()
