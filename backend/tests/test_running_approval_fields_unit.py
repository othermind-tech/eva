"""
GET /executions/running: the open approval question on the row of a run that waits (frontend request, 2026-12-01).

While a run waits for the user's approval its row also carries approval_token, tool_name, scope and expires_at, so a client that was
closed and opened again shows the full question and can approve or reject at once. The fields are null for every other row; they are
for the owner only; they are gone once the question is answered, times out or the run is cancelled; a stale hash is never believed.
The real gate_approval is driven the way tests/test_daemon_approval_unit.py does it; the real endpoint function is called.
"""
from __future__ import annotations

import asyncio
import time
import unittest
import uuid
from unittest.mock import patch

import core.execution.worker  # noqa: F401  (binds the real AgentEngine first, see test_daemon_approval_unit.py)
from core.execution.models import ExecutionStatus

FIELDS = ("approval_token", "tool_name", "scope", "expires_at")


def _uid(prefix="ra"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _execution(user_id, mode="conversational"):
    from core.execution import execution_registry
    from core.execution.redis_registry import redis_execution_registry
    ex = await execution_registry.create_execution_record(
        conversation_id=_uid("conv"), user_id=user_id, session_id="", execution_mode=mode, execution_id=_uid("ex"),
    )
    ex.status = ExecutionStatus.RUNNING
    await redis_execution_registry.mark_execution_running(ex.execution_id)
    return ex


class _Gate:
    """The real gate_approval, running in a task; the test answers it."""

    def __init__(self, test, execution, *, timeout_seconds=30, tool="shell", scope="risk", note="Risk: high. why"):
        from core.tools import approval
        self.execution = execution
        for name in ("write_gate_marker", "delete_gate_marker"):
            p = patch.object(approval, name)
            p.start()
            test.addCleanup(p.stop)
        self.task = asyncio.ensure_future(approval.gate_approval(
            execution=execution, call_id="c1", tool_name=tool, authority="mutating", arguments={"cmd": ["ls"]},
            timeout_seconds=timeout_seconds, scope=scope, note=note,
        ))
        test.addCleanup(self.task.cancel)

    async def token(self):
        from core.execution.redis_registry import redis_execution_registry
        client = await redis_execution_registry.connect()
        for _ in range(250):
            token = await client.hget(f"execution:{self.execution.execution_id}", "pending_approval_token")
            if token:
                return token
            await asyncio.sleep(0.02)
        raise AssertionError("the approval never became pending")

    async def answer(self, approved):
        from core.tools.approval import resolve_approval
        return await resolve_approval(await self.token(), approved=approved)


async def _rows(user_id):
    from api.executions import list_running_executions
    return {r.execution_id: r for r in await list_running_executions(auth={"user_id": user_id})}


async def _hash(execution):
    from core.execution.redis_registry import redis_execution_registry
    return await (await redis_execution_registry.connect()).hgetall(f"execution:{execution.execution_id}")


class TestTheRowWhileItWaits(unittest.IsolatedAsyncioTestCase):

    async def test_a_waiting_run_carries_the_question_and_a_running_one_carries_nothing(self):
        user = _uid("u")
        waiting, busy = await _execution(user), await _execution(user)
        gate = _Gate(self, waiting, tool="shell", scope="risk")
        token = await gate.token()
        rows = await _rows(user)
        w, b = rows[waiting.execution_id], rows[busy.execution_id]
        self.assertEqual(w.status, "awaiting_approval")
        self.assertEqual((w.approval_token, w.tool_name, w.scope), (token, "shell", "risk"))
        self.assertGreater(w.expires_at, time.time() + 20)
        self.assertLessEqual(w.expires_at, time.time() + 30)
        self.assertEqual([getattr(b, f) for f in FIELDS], [None] * 4)         # the fields exist and are null
        self.assertEqual(b.status, "running")
        await gate.answer(True)
        await gate.task

    async def test_the_scope_is_what_the_gate_was_asked_with(self):
        for scope in ("risk", "path", "tool", "policy"):
            with self.subTest(scope):
                user = _uid("u")
                ex = await _execution(user)
                gate = _Gate(self, ex, scope=scope, tool="write_file")
                await gate.token()
                row = (await _rows(user))[ex.execution_id]
                self.assertEqual((row.scope, row.tool_name), (scope, "write_file"))
                await gate.answer(False)
                await gate.task

    async def test_a_daemon_row_carries_it_too(self):
        user = _uid("u")
        ex = await _execution(user, mode="daemon")
        ex.caller_agent_name = "nightly"
        gate = _Gate(self, ex, scope="path")
        token = await gate.token()
        row = (await _rows(user))[ex.execution_id]
        self.assertEqual((row.daemon_name, row.approval_token, row.scope), ("nightly", token, "path"))
        await gate.answer(True)
        await gate.task

    async def test_the_token_on_the_row_is_the_one_that_resolves_it(self):
        from core.tools.approval import resolve_approval
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex)
        await gate.token()
        token = (await _rows(user))[ex.execution_id].approval_token
        self.assertTrue(await resolve_approval(token, approved=True))
        self.assertTrue(await gate.task)


class TestOwnerOnly(unittest.IsolatedAsyncioTestCase):

    async def test_another_user_never_sees_the_run_or_its_token(self):
        owner, other = _uid("u"), _uid("u")
        ex = await _execution(owner)
        gate = _Gate(self, ex)
        token = await gate.token()
        theirs = await _rows(other)
        self.assertNotIn(ex.execution_id, theirs)
        self.assertNotIn(token, repr([r.dict() for r in theirs.values()]))
        self.assertIn(ex.execution_id, await _rows(owner))
        await gate.answer(True)
        await gate.task

    async def test_a_hash_that_belongs_to_someone_else_is_not_believed(self):
        """Defence in depth: even if a row of this user pointed at a hash with another owner, no token comes out."""
        from api.executions import _open_approval
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex)
        await gate.token()
        self.assertTrue(await _open_approval(ex, user))
        self.assertEqual(await _open_approval(ex, _uid("someone-else")), {})
        await gate.answer(True)
        await gate.task


class TestItIsGoneWhenTheQuestionIsOver(unittest.IsolatedAsyncioTestCase):

    async def assert_gone(self, user, ex):
        row = (await _rows(user)).get(ex.execution_id)
        if row is not None:
            self.assertEqual([getattr(row, f) for f in FIELDS], [None] * 4)
        h = await _hash(ex)
        for k in ("pending_approval_token", "pending_approval_tool", "pending_approval_scope", "pending_approval_expires_at"):
            self.assertNotIn(k, h)

    async def test_after_an_approval(self):
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex)
        await gate.answer(True)
        self.assertTrue(await gate.task)
        await self.assert_gone(user, ex)
        self.assertEqual((await _rows(user))[ex.execution_id].status, "running")

    async def test_after_a_rejection(self):
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex)
        await gate.answer(False)
        self.assertFalse(await gate.task)
        await self.assert_gone(user, ex)

    async def test_after_a_timeout(self):
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex, timeout_seconds=1)
        await gate.token()
        self.assertFalse(await asyncio.wait_for(gate.task, 10))
        await self.assert_gone(user, ex)

    async def test_after_the_run_is_cancelled_while_it_waits(self):
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex, timeout_seconds=60)
        await gate.token()
        ex.cancel_token.cancelled = True                 # what POST /cancel or a daemon's cancel watcher does
        self.assertFalse(await asyncio.wait_for(gate.task, 15))
        await self.assert_gone(user, ex)

    async def test_a_second_question_replaces_the_first_one(self):
        user = _uid("u")
        ex = await _execution(user)
        first = _Gate(self, ex, tool="write_file", scope="path")
        t1 = await first.token()
        await first.answer(True)
        await first.task
        second = _Gate(self, ex, tool="shell", scope="risk")
        for _ in range(250):
            row = (await _rows(user))[ex.execution_id]
            if row.approval_token and row.approval_token != t1:
                break
            await asyncio.sleep(0.02)
        self.assertNotEqual(row.approval_token, t1)
        self.assertEqual((row.tool_name, row.scope), ("shell", "risk"))
        await second.answer(True)
        await second.task


class TestAStaleRecordIsNeverBelieved(unittest.IsolatedAsyncioTestCase):

    async def test_fields_in_the_hash_without_a_pending_token_are_ignored(self):
        from api.executions import _open_approval
        from core.execution.redis_registry import redis_execution_registry
        user = _uid("u")
        ex = await _execution(user)
        ex.status = ExecutionStatus.AWAITING_APPROVAL
        client = await redis_execution_registry.connect()
        await client.hset(f"execution:{ex.execution_id}", mapping={
            "user_id": user, "pending_approval_token": "dead-token", "pending_approval_tool": "shell",
            "pending_approval_scope": "risk", "pending_approval_expires_at": str(time.time() + 100)})
        self.assertEqual(await _open_approval(ex, user), {})                  # the broker holds no pending key for that token

    async def test_an_expired_question_is_not_shown(self):
        from api.executions import _open_approval
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex, timeout_seconds=30)
        await gate.token()
        from core.execution.redis_registry import redis_execution_registry
        await (await redis_execution_registry.connect()).hset(
            f"execution:{ex.execution_id}", "pending_approval_expires_at", str(time.time() - 1))
        self.assertEqual(await _open_approval(ex, user), {})
        await gate.answer(True)
        await gate.task

    async def test_a_run_that_is_not_waiting_shows_nothing_even_with_fields_left_in_the_hash(self):
        from api.executions import _open_approval
        user = _uid("u")
        ex = await _execution(user)                     # status running
        gate = _Gate(self, ex)
        await gate.token()
        ex.status = ExecutionStatus.RUNNING             # the in-memory status says it is not waiting
        self.assertEqual(await _open_approval(ex, user), {})
        ex.status = ExecutionStatus.AWAITING_APPROVAL
        await gate.answer(True)
        await gate.task

    async def test_a_broken_broker_gives_a_row_without_the_fields_not_an_error(self):
        from api.executions import _open_approval
        user = _uid("u")
        ex = await _execution(user)
        ex.status = ExecutionStatus.AWAITING_APPROVAL
        with patch("core.execution.redis_registry.redis_execution_registry.connect", side_effect=RuntimeError("down")):
            self.assertEqual(await _open_approval(ex, user), {})


class TestTheGateStillWorksWhenTheDetailsCannotBeWritten(unittest.IsolatedAsyncioTestCase):

    async def test_a_failing_write_of_the_details_does_not_change_the_answer(self):
        from core.execution.redis_registry import redis_execution_registry
        user = _uid("u")
        ex = await _execution(user)
        client = await redis_execution_registry.connect()
        real = client.hset

        async def flaky(key, field=None, value=None, mapping=None):
            if mapping and "pending_approval_tool" in mapping:
                raise RuntimeError("write failed")
            return await real(key, field, value, mapping)
        with patch.object(client, "hset", new=flaky):
            gate = _Gate(self, ex)
            await gate.answer(True)
            self.assertTrue(await gate.task)


if __name__ == "__main__":
    unittest.main()
