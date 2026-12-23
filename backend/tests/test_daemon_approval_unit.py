"""
A tool call that waits for the user's approval in a run nobody is watching (a daemon, or a chat the user has left).

Found 2026-11-30 (frontend check): a daemon in `always_ask` waited an hour for an approval nobody was told about, and
then the run was recorded as "completed" with no error. What these tests pin:

  1. the approval gate tells the user's event feed (`execution.awaiting_approval`, then `execution.approval_resolved`),
     with the daemon's name, the tool, the scope, the token and the expiry; the stream chunk carries `expires_at` too
  2. a rejection and a timeout set a reason on the execution, and the model is told a timeout is not a rejection
  3. a daemon run that is cancelled (rejected, timed out, cancelled by the user) is recorded as cancelled with a real
     message, publishes `daemon.cancelled`, and is neither a success nor a failure to the daemon's lifecycle
  4. `record_cancelled` leaves the failure count alone (three rejections must not disable a daemon)
  5. `GET /executions/running` names the daemon

Everything runs on the real broker, registry, gate, dispatcher helper and daemon runner; only the model (the fake agent),
the metrics rows and the gate's marker file are replaced.
"""
from __future__ import annotations

import asyncio
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.broker import local_broker as _broker
# The worker module binds `AgentEngine` by name when it is first imported. A test below patches `core.agent_engine.AgentEngine` while
# run_daemon imports the worker for the first time, which would leave the fake engine bound in the worker for every test after it
# (seen when this file ran before test_record_hooks_unit.py). Importing the worker here, before any patch, binds the real one.
import core.execution.worker  # noqa: F401
from core.execution.models import ExecutionStatus


def _uid(prefix="da"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _execution(user_id, *, mode="daemon", name="nightly"):
    """A real registered execution, running, the way core/daemons/runner.py makes one."""
    from core.execution import execution_registry
    from core.execution.redis_registry import redis_execution_registry
    ex = await execution_registry.create_execution_record(
        conversation_id=_uid("conv"), user_id=user_id, session_id="", execution_mode=mode, execution_id=_uid("ex"),
    )
    ex.status = ExecutionStatus.RUNNING
    await redis_execution_registry.mark_execution_running(ex.execution_id)
    if mode == "daemon":
        ex.caller_agent_name = name
    return ex


async def _next_event(sub, name, timeout=5):
    """The next event of this name on the user's feed."""
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise AssertionError(f"no {name!r} event arrived")
        payload = await asyncio.wait_for(sub.queue.get(), timeout=left)
        if payload.get("event") == name:
            return payload


class _Gate:
    """Runs the real gate_approval in a task and lets the test answer it."""

    def __init__(self, test, execution, *, timeout_seconds=30, tool="file_write", scope="tool"):
        self.execution = execution
        self.sub = _broker.subscribe_events(execution.user_id)
        test.addCleanup(_broker.unsubscribe_events, execution.user_id, self.sub)
        from core.tools import approval
        self._patches = [
            patch.object(approval, "write_gate_marker"),
            patch.object(approval, "delete_gate_marker"),
        ]
        for p in self._patches:
            p.start()
            test.addCleanup(p.stop)
        self.task = asyncio.ensure_future(approval.gate_approval(
            execution=execution, call_id="c1", tool_name=tool, authority="mutating",
            arguments={"path": "x"}, timeout_seconds=timeout_seconds, scope=scope,
        ))
        test.addCleanup(self.task.cancel)

    async def waiting(self):
        if not hasattr(self, "_event"):                  # the feed is read once; later calls get the same event
            self._event = await _next_event(self.sub, "execution.awaiting_approval")
        return self._event

    async def answer(self, approved):
        from core.tools.approval import resolve_approval
        return await resolve_approval((await self.waiting())["approval_token"], approved=approved)


# ---------------------------------------------------------------------------------------------------------------------
# 1. the events and the chunk
# ---------------------------------------------------------------------------------------------------------------------

class TestGateEvents(unittest.IsolatedAsyncioTestCase):

    async def test_a_daemon_that_waits_is_announced_with_everything_the_client_needs(self):
        user = _uid("u")
        ex = await _execution(user, name="nightly-report")
        gate = _Gate(self, ex, timeout_seconds=30, tool="file_write", scope="path")
        before = time.time()
        event = await gate.waiting()
        self.assertEqual(event["daemon_name"], "nightly-report")
        self.assertEqual(event["execution_id"], ex.execution_id)
        self.assertEqual(event["conversation_id"], ex.conversation_id)
        self.assertEqual(event["execution_mode"], "daemon")
        self.assertEqual(event["tool_name"], "file_write")
        self.assertEqual(event["scope"], "path")
        self.assertTrue(event["approval_token"])
        self.assertAlmostEqual(event["expires_at"], before + 30, delta=3)
        self.assertEqual(event["user_id"], user)
        self.assertIn("file_write", event["summary"])
        # the fixed fields are never replaced by the extra ones
        self.assertEqual(set(event) >= {"event", "execution_id", "user_id", "daemon_name", "summary", "ts"}, True)
        await gate.answer(True)
        await gate.task

    async def test_extra_fields_never_replace_the_fixed_ones(self):
        from core.events_publisher import publish_user_event
        user = _uid("u")
        sub = _broker.subscribe_events(user)
        self.addCleanup(_broker.unsubscribe_events, user, sub)
        await publish_user_event(user_id=user, event="execution.awaiting_approval", execution_id="ex-1", summary="s",
                                 daemon_name="d", extra={"event": "x", "user_id": "someone-else", "execution_id": "ex-2",
                                                         "daemon_name": "other", "tool_name": "t"})
        payload = sub.queue.get_nowait()
        self.assertEqual((payload["event"], payload["user_id"], payload["execution_id"], payload["daemon_name"]),
                         ("execution.awaiting_approval", user, "ex-1", "d"))
        self.assertEqual(payload["tool_name"], "t")                      # the new field is there

    async def test_the_stream_chunk_carries_the_expiry_and_a_late_subscriber_gets_it(self):
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex, timeout_seconds=30)
        event = await gate.waiting()
        # what GET /eva_response replays to a subscriber that opens after the pause began: the buffer from the start
        chunks = _broker.get_shadow_buffer(ex.execution_id).chunks_from(0)
        asked = [c for c in chunks if c.get("type") == "approval_required"]
        self.assertEqual(len(asked), 1)
        self.assertEqual(asked[0]["approval_token"], event["approval_token"])
        self.assertAlmostEqual(asked[0]["expires_at"], event["expires_at"], delta=1)
        self.assertEqual(asked[0]["tool_name"], "file_write")
        await gate.answer(True)
        await gate.task

    async def test_the_run_shows_as_awaiting_approval_in_the_running_list_with_the_daemons_name(self):
        from api.executions import list_running_executions
        user = _uid("u")
        daemon_ex = await _execution(user, name="watcher")
        chat_ex = await _execution(user, mode="conversational")
        gate = _Gate(self, daemon_ex, timeout_seconds=30)
        await gate.waiting()
        rows = {r.execution_id: r for r in await list_running_executions(auth={"user_id": user})}
        self.assertEqual(rows[daemon_ex.execution_id].status, "awaiting_approval")
        self.assertEqual(rows[daemon_ex.execution_id].daemon_name, "watcher")
        self.assertEqual(rows[daemon_ex.execution_id].conversation_id, daemon_ex.conversation_id)
        self.assertIsNone(rows[chat_ex.execution_id].daemon_name)          # only daemon rows carry a name
        await gate.answer(True)
        await gate.task

    async def test_a_chat_run_is_announced_too_without_a_daemon_name(self):
        user = _uid("u")
        ex = await _execution(user, mode="conversational")
        gate = _Gate(self, ex)
        event = await gate.waiting()
        self.assertIsNone(event["daemon_name"])
        self.assertEqual(event["execution_mode"], "conversational")
        await gate.answer(True)
        await gate.task

    async def test_only_the_owner_hears_about_it(self):
        user, other = _uid("u"), _uid("u")
        ex = await _execution(user)
        stranger = _broker.subscribe_events(other)
        self.addCleanup(_broker.unsubscribe_events, other, stranger)
        gate = _Gate(self, ex)
        await gate.waiting()
        await gate.answer(True)
        await gate.task
        self.assertTrue(stranger.queue.empty())

    async def test_approved_rejected_and_timed_out_are_each_announced_as_resolved(self):
        for how, expect in (("approve", "approved"), ("reject", "rejected"), ("timeout", "timed_out")):
            with self.subTest(how=how):
                user = _uid("u")
                ex = await _execution(user)
                gate = _Gate(self, ex, timeout_seconds=1 if how == "timeout" else 30)
                token = (await gate.waiting())["approval_token"]
                if how != "timeout":
                    await gate.answer(how == "approve")
                ok = await gate.task
                resolved = await _next_event(gate.sub, "execution.approval_resolved")
                self.assertEqual(resolved["decision"], expect)
                self.assertEqual(resolved["approval_token"], token)
                self.assertEqual(resolved["tool_name"], "file_write")
                self.assertEqual(ok, how == "approve")

    async def test_a_notification_that_cannot_be_sent_does_not_change_the_answer(self):
        user = _uid("u")
        ex = await _execution(user)
        from core.execution.redis_registry import redis_execution_registry
        from core.tools.approval import resolve_approval
        with patch("core.events_publisher.publish_user_event", new=AsyncMock(side_effect=RuntimeError("feed down"))):
            gate = _Gate(self, ex, timeout_seconds=30)
            client = await redis_execution_registry.connect()
            token = None
            for _ in range(150):                         # the prompt is pending once the broker holds its token
                token = await client.hget(f"execution:{ex.execution_id}", "pending_approval_token")
                if token:
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(token)
            await resolve_approval(token, approved=True)
            self.assertTrue(await gate.task)


# ---------------------------------------------------------------------------------------------------------------------
# 2. the reason, and what the model is told
# ---------------------------------------------------------------------------------------------------------------------

class TestCancelReason(unittest.IsolatedAsyncioTestCase):

    async def test_a_rejection_sets_the_reason_the_tool_and_the_cancel_token(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex)
        await gate.answer(False)
        self.assertFalse(await gate.task)
        self.assertEqual((ex.cancel_reason, ex.cancel_detail), ("user_rejected_tool", "file_write"))
        self.assertTrue(ex.cancel_token.cancelled)
        self.assertEqual(ex.status, ExecutionStatus.CANCELLED)

    async def test_a_timeout_sets_its_own_reason(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=1)
        self.assertFalse(await gate.task)
        self.assertEqual((ex.cancel_reason, ex.cancel_detail), ("approval_timeout", "file_write"))
        self.assertTrue(ex.cancel_token.cancelled)

    async def test_an_approval_leaves_no_reason(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex)
        await gate.answer(True)
        self.assertTrue(await gate.task)
        self.assertEqual(ex.cancel_reason, "")
        self.assertFalse(ex.cancel_token.cancelled)

    def test_the_model_is_told_a_timeout_is_not_a_rejection(self):
        from core.tools.dispatcher import _not_approved_message
        timed_out = _not_approved_message(SimpleNamespace(cancel_reason="approval_timeout"), "rejected text")
        self.assertIn("in time", timed_out)
        self.assertNotIn("rejected", timed_out)
        self.assertEqual(_not_approved_message(SimpleNamespace(cancel_reason="user_rejected_tool"), "rejected text"), "rejected text")
        self.assertEqual(_not_approved_message(SimpleNamespace(cancel_reason=""), "rejected text"), "rejected text")
        self.assertEqual(_not_approved_message(MagicMock(), "rejected text"), "rejected text")        # a mock is not a timeout
        self.assertEqual(_not_approved_message(None, "rejected text"), "rejected text")

    async def test_the_dispatcher_returns_the_timeout_message_end_to_end(self):
        """Through the real dispatcher: a gate that times out gives the model the timeout text, a rejection the old text."""
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        from core.types import ToolErrorType
        load_all_tools()
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        for reason, expect_in, expect_not in (("approval_timeout", "in time", "rejected"), ("user_rejected_tool", "rejected", "in time")):
            with self.subTest(reason=reason):
                ex = await _execution(_uid("u"))

                async def refuse(**kw):
                    ex.cancel_reason = reason
                    return False
                with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(side_effect=refuse)), \
                     patch("core.tools.dispatcher._should_require_approval", new=AsyncMock(return_value=True)):
                    result = await ToolDispatcher.execute_tool(
                        call_id=_uid("call"), tool_name="write_file",
                        arguments={"path": "does-not-matter.txt", "content": "x"},
                        tool_classes=reg.all_tools(), execution_metadata={"execution": ex},
                    )
                self.assertEqual(result.error_type, ToolErrorType.PERMISSION)
                self.assertIn(expect_in, result.error_message)
                self.assertNotIn(expect_not, result.error_message)


# ---------------------------------------------------------------------------------------------------------------------
# 3. the daemon run
# ---------------------------------------------------------------------------------------------------------------------

def _daemon(name="nightly", daemon_id=None, user_id=None):
    d = MagicMock()
    d.id = daemon_id or _uid("daemon")
    d.user_id = user_id or _uid("u")
    d.name = name
    d.description = "d"
    d.model, d.provider = "gpt-x", "openai"
    d.trigger_message = None
    d.system_prompt = None
    d.project_id = None
    d.tools = []
    d.max_steps = 5
    return d


class TestDaemonRunCancelled(unittest.IsolatedAsyncioTestCase):
    """run_daemon with the real gate; the fake agent stops quietly after the gate says no, exactly as AgentEngine does."""

    async def _run(self, how, *, text_before="partial work. "):
        from core.daemons.runner import run_daemon
        from core.tools import approval

        daemon = _daemon()
        sub = _broker.subscribe_events(daemon.user_id)
        self.addCleanup(_broker.unsubscribe_events, daemon.user_id, sub)
        seen = {}

        class _FakeAgent:
            def __init__(self, **kwargs):
                seen["execution"] = kwargs["execution"]

            async def call(self, messages, stream=True):
                yield MagicMock(type="text", content=text_before)
                await approval.gate_approval(
                    execution=seen["execution"], call_id="c1", tool_name="file_write", authority="mutating",
                    arguments={"path": "x"}, timeout_seconds=1 if how == "timeout" else 30,
                )
                # the engine's own behaviour once the token is set: the loop ends, no error chunk, no exception
                return

        metrics = AsyncMock()
        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={}), \
             patch("core.providers.usability.check_target", return_value=None), \
             patch("core.mcp.manager.MCPManager") as mcp, \
             patch("core.agent_engine.AgentEngine", new=_FakeAgent), \
             patch.object(approval, "write_gate_marker"), patch.object(approval, "delete_gate_marker"):
            sess.return_value.__aenter__ = AsyncMock(return_value=metrics)
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            mcp.return_value.register_tools_for_user = AsyncMock()

            task = asyncio.ensure_future(run_daemon(daemon=daemon, execution_id=_uid("exec")))
            if how in ("reject", "approve"):
                event = await _next_event(sub, "execution.awaiting_approval")
                self.assertEqual(event["daemon_name"], daemon.name)
                from core.tools.approval import resolve_approval
                await resolve_approval(event["approval_token"], approved=(how == "approve"))
            result = await asyncio.wait_for(task, timeout=15)
        return SimpleNamespace(result=result, repo=repo, sub=sub, daemon=daemon)

    async def test_a_rejection_is_recorded_as_cancelled_not_completed(self):
        r = await self._run("reject")
        self.assertFalse(r.result["success"])
        self.assertTrue(r.result["cancelled"])
        self.assertEqual(r.result["cancel_reason"], "user_rejected_tool")
        self.assertIn("rejected 'file_write'", r.result["error"])
        self.assertEqual(r.result["failure_class"], "cancelled")
        self.assertEqual(r.result["output"], "partial work. ")           # what it had done is kept
        last = r.repo.upsert.await_args_list[-1].args[1]
        self.assertEqual(last["status"], "cancelled")
        self.assertEqual(last["termination_reason"], "ApprovalRejected")
        self.assertIn("rejected 'file_write'", last["error_message"])

    async def test_a_timeout_says_the_time_ran_out(self):
        r = await self._run("timeout")
        self.assertTrue(r.result["cancelled"])
        self.assertEqual(r.result["cancel_reason"], "approval_timeout")
        self.assertIn("none came within", r.result["error"])
        self.assertIn("'file_write'", r.result["error"])
        last = r.repo.upsert.await_args_list[-1].args[1]
        self.assertEqual((last["status"], last["termination_reason"]), ("cancelled", "ApprovalTimeout"))

    async def test_the_user_feed_gets_daemon_cancelled_not_completed(self):
        r = await self._run("reject")
        names = []
        while not r.sub.queue.empty():
            names.append(r.sub.queue.get_nowait())
        events = [e["event"] for e in names]
        self.assertIn("daemon.cancelled", events)
        self.assertNotIn("daemon.completed", events)
        self.assertNotIn("daemon.failed", events)
        cancelled = next(e for e in names if e["event"] == "daemon.cancelled")
        self.assertEqual(cancelled["daemon_name"], r.daemon.name)
        self.assertEqual(cancelled["cancel_reason"], "user_rejected_tool")
        self.assertIn("rejected 'file_write'", cancelled["summary"])

    async def test_an_approved_call_still_completes_normally(self):
        r = await self._run("approve")
        self.assertTrue(r.result["success"])
        self.assertFalse(r.result["cancelled"])
        self.assertEqual(r.result["error"], "")
        self.assertEqual(r.repo.upsert.await_args_list[-1].args[1]["status"], "completed")

    async def test_a_user_cancel_is_recorded_as_cancelled_with_the_users_reason(self):
        """POST /cancel marks the broker 'cancelled' with reason 'user'; the watcher sets the token; the engine stops quietly."""
        from core.daemons.runner import run_daemon
        import core.execution.worker as worker_mod
        from core.execution import execution_registry

        daemon = _daemon()
        started = asyncio.Event()

        class _FakeAgent:
            def __init__(self, **kwargs):
                self.execution = kwargs["execution"]

            async def call(self, messages, stream=True):
                started.set()
                for _ in range(200):                                    # "a tool call in flight"
                    if self.execution.cancel_token.cancelled:
                        return                                          # the engine's quiet stop
                    await asyncio.sleep(0.02)
                yield MagicMock(type="text", content="never cancelled")

        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={}), \
             patch("core.providers.usability.check_target", return_value=None), \
             patch("core.mcp.manager.MCPManager") as mcp, \
             patch("core.agent_engine.AgentEngine", new=_FakeAgent), \
             patch.object(worker_mod, "_CANCEL_WATCH_POLL_SECONDS", 0.05):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            mcp.return_value.register_tools_for_user = AsyncMock()
            task = asyncio.ensure_future(run_daemon(daemon=daemon, execution_id=_uid("exec")))
            await asyncio.wait_for(started.wait(), timeout=3)
            await asyncio.sleep(0.05)
            self.assertTrue(await execution_registry.cancel_latest(daemon.id))
            result = await asyncio.wait_for(task, timeout=10)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["cancel_reason"], "user")
        self.assertEqual(result["error"], "Cancelled by the user.")
        self.assertEqual(repo.upsert.await_args_list[-1].args[1]["status"], "cancelled")

    async def test_a_real_failure_is_still_a_failure(self):
        from core.daemons.runner import run_daemon

        daemon = _daemon()

        class _Boom:
            def __init__(self, **kwargs):
                pass

            async def call(self, messages, stream=True):
                raise ValueError("the model call broke")
                yield  # pragma: no cover

        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={}), \
             patch("core.providers.usability.check_target", return_value=None), \
             patch("core.mcp.manager.MCPManager") as mcp, \
             patch("core.agent_engine.AgentEngine", new=_Boom):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            mcp.return_value.register_tools_for_user = AsyncMock()
            result = await run_daemon(daemon=daemon, execution_id=_uid("exec"))
        self.assertFalse(result["success"])
        self.assertFalse(result["cancelled"])
        self.assertEqual(repo.upsert.await_args_list[-1].args[1]["status"], "failed")


# ---------------------------------------------------------------------------------------------------------------------
# 4. the lifecycle
# ---------------------------------------------------------------------------------------------------------------------

class TestRecordCancelled(unittest.IsolatedAsyncioTestCase):

    async def _daemon_row(self, **extra):
        from core.daemons.registry import daemon_registry
        user, name = _uid("u"), _uid("d")
        await daemon_registry.upsert(user, {"name": name, "description": "d", "trigger_message": "t",
                                            "system_prompt": "s", "tools": [], "max_steps": 3, **extra})
        return daemon_registry, user, name

    async def test_a_cancel_leaves_the_failure_count_and_the_last_error_alone(self):
        reg, user, name = await self._daemon_row(run_interval_seconds=60)
        await reg.record_failure(user, name, error="boom 1")
        await reg.record_failure(user, name, error="boom 2")
        await reg.set_lifecycle_status(user, name, "running", execution_id="exec-1")
        before = await reg.get(user, name)
        self.assertEqual(before.failure_count, 2)

        await reg.record_cancelled(user, name)
        after = await reg.get(user, name)
        self.assertEqual(after.failure_count, 2)                       # not counted: not a success, not a failure
        self.assertEqual(after.last_error, "boom 2")
        self.assertEqual(after.lifecycle_status, "idle")               # settled, not stuck on "running"
        self.assertIsNone(after.current_execution_id)
        self.assertTrue(after.enabled)
        self.assertIsNotNone(after.next_run_at)
        await reg.delete(user, name)

    async def test_many_cancels_never_disable_a_daemon_but_failures_do(self):
        reg, user, name = await self._daemon_row(run_interval_seconds=60, max_retries=2)
        for _ in range(6):
            await reg.record_cancelled(user, name)
        self.assertTrue((await reg.get(user, name)).enabled)
        self.assertEqual((await reg.get(user, name)).failure_count, 0)
        for _ in range(3):                                             # the control: the same count of failures disables it
            await reg.record_failure(user, name, error="boom")
        self.assertFalse((await reg.get(user, name)).enabled)
        await reg.delete(user, name)

    async def test_a_paused_daemon_stays_paused(self):
        reg, user, name = await self._daemon_row(run_interval_seconds=60)
        await reg.set_lifecycle_status(user, name, "paused")
        await reg.record_cancelled(user, name)
        self.assertEqual((await reg.get(user, name)).lifecycle_status, "paused")
        await reg.delete(user, name)

    async def test_a_daemon_without_an_interval_is_not_rescheduled(self):
        reg, user, name = await self._daemon_row()
        await reg.record_cancelled(user, name)
        self.assertIsNone((await reg.get(user, name)).next_run_at)
        await reg.delete(user, name)

    async def test_an_unknown_daemon_is_a_no_op(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.record_cancelled(_uid("u"), "no-such-daemon")


class TestOutcomeIsSettledInOnePlace(unittest.IsolatedAsyncioTestCase):
    """Every place that runs a daemon settles its lifecycle through `record_outcome`, so a cancel cannot be missed in one."""

    async def test_record_outcome_picks_cancelled_success_or_failure(self):
        from core.daemons.registry import DaemonRegistry
        reg = DaemonRegistry()
        for m in ("record_cancelled", "record_success", "record_failure"):
            setattr(reg, m, AsyncMock())
        cases = (
            ({"success": False, "cancelled": True, "error": "x"}, "record_cancelled"),
            ({"success": True, "cancelled": False}, "record_success"),
            ({"success": True}, "record_success"),
            ({"success": False, "error": "boom"}, "record_failure"),
            ({"success": False}, "record_failure"),
            ({"success": True, "cancelled": True}, "record_cancelled"),      # a cancel wins whatever else is said
        )
        for result, expect in cases:
            with self.subTest(result=result):
                for m in ("record_cancelled", "record_success", "record_failure"):
                    getattr(reg, m).reset_mock()
                await reg.record_outcome("u", "d", result)
                getattr(reg, expect).assert_awaited_once()
                for m in {"record_cancelled", "record_success", "record_failure"} - {expect}:
                    getattr(reg, m).assert_not_awaited()
        reg.record_failure.reset_mock()
        await reg.record_outcome("u", "d", {"success": False, "error": "boom"})
        reg.record_failure.assert_awaited_once_with("u", "d", error="boom")          # the error text is kept

    async def test_the_scheduler_hands_the_result_over(self):
        from core.daemons.scheduler import DaemonScheduler
        daemon = SimpleNamespace(name="d", user_id="u")
        reg = MagicMock()
        reg.record_outcome = AsyncMock()
        result = {"success": False, "cancelled": True, "error": "x"}
        with patch("core.daemons.runner.run_daemon", new=AsyncMock(return_value=result)),              patch("core.daemons.registry.daemon_registry", new=reg):
            await DaemonScheduler()._fire(daemon)
        reg.record_outcome.assert_awaited_once_with("u", "d", result)

    async def test_the_scheduler_records_a_crash_as_a_failure_with_its_text(self):
        from core.daemons.scheduler import DaemonScheduler
        daemon = SimpleNamespace(name="d", user_id="u")
        reg = MagicMock()
        reg.record_outcome = AsyncMock()
        with patch("core.daemons.runner.run_daemon", new=AsyncMock(side_effect=RuntimeError("boom"))),              patch("core.daemons.registry.daemon_registry", new=reg):
            await DaemonScheduler()._fire(daemon)
        args = reg.record_outcome.await_args.args
        self.assertEqual((args[0], args[1], args[2]["success"], args[2]["error"]), ("u", "d", False, "boom"))

    async def test_the_trigger_endpoint_hands_the_result_over(self):
        from api import daemons as api_daemons
        daemon = SimpleNamespace(name="d", user_id="u", enabled=True, project_id=None, lifecycle_status="idle")
        result = {"success": False, "cancelled": True, "error": "x"}
        reg = MagicMock()
        reg.get = AsyncMock(return_value=daemon)
        reg.set_lifecycle_status = AsyncMock()
        reg.record_outcome = AsyncMock()
        with patch.object(api_daemons, "daemon_registry", reg), patch("core.daemons.registry.daemon_registry", new=reg), \
                patch("core.daemons.runner.run_daemon", new=AsyncMock(return_value=result)):
            await api_daemons.trigger_daemon("d", auth={"user_id": "u"})
            for _ in range(20):
                await asyncio.sleep(0)
        reg.record_outcome.assert_awaited_once_with("u", "d", result)

    def test_every_start_goes_through_the_run_queue_which_records_the_outcome(self):
        """The five places that start a daemon record nothing themselves: the queue runs it and hands the result over."""
        for rel in ("api/webhooks.py", "main.py", "core/daemons/scheduler.py", "api/daemons.py", "tools/default/daemon_tools.py"):
            with self.subTest(file=rel):
                src = open(rel, encoding="utf-8").read()
                self.assertRegex(src, r"(run_queue|_queue)\.submit\(")
                self.assertNotIn("import run_daemon", src)          # none of them runs a daemon itself
                self.assertNotIn(".record_failure(", src)           # the failure path goes through record_outcome as well
                if rel != "api/daemons.py":                          # (that file's reset endpoint reuses record_success on purpose)
                    self.assertNotIn(".record_success(", src)
        queue = open("core/daemons/run_queue.py", encoding="utf-8").read()
        self.assertEqual(queue.count("daemon_registry.record_outcome("), 1)
        self.assertNotIn("record_success(", queue)
        self.assertNotIn("record_failure(", queue)


# ---------------------------------------------------------------------------------------------------------------------
# 5. Q-16: a cancel releases a run that waits for approval; a finished daemon run says finished
# ---------------------------------------------------------------------------------------------------------------------

class TestCancelReleasesTheWait(unittest.IsolatedAsyncioTestCase):

    async def _released(self, gate, within=8):
        return await asyncio.wait_for(gate.task, timeout=within)

    async def test_the_cancel_token_ends_the_wait_at_once(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=60)
        await gate.waiting()
        t0 = time.monotonic()
        ex.cancel_token.cancelled = True                      # what a daemon's cancel watcher or POST /cancel does
        self.assertFalse(await self._released(gate))
        self.assertLess(time.monotonic() - t0, 6)
        self.assertEqual((ex.cancel_reason, ex.cancel_detail), ("user", "file_write"))
        self.assertEqual(ex.status, ExecutionStatus.CANCELLED)
        resolved = await _next_event(gate.sub, "execution.approval_resolved")
        self.assertEqual(resolved["decision"], "cancelled")
        self.assertIn("cancelled", resolved["summary"])

    async def test_the_brokers_cancelled_status_ends_the_wait_too(self):
        from core.execution.redis_registry import redis_execution_registry
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=60)
        await gate.waiting()
        await redis_execution_registry.mark_execution_cancelled(ex.execution_id, reason="user")   # the token is still untouched
        self.assertFalse(await self._released(gate))
        self.assertEqual(ex.cancel_reason, "user")

    async def test_the_real_cancel_path_releases_it_without_an_error(self):
        """cancel_latest also moves the in-memory status to cancelled; the gate must not trip over that."""
        from core.execution import execution_registry
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=60)
        await gate.waiting()
        self.assertTrue(await execution_registry.cancel_latest(ex.conversation_id))
        self.assertFalse(await self._released(gate))
        self.assertEqual(ex.status, ExecutionStatus.CANCELLED)

    async def test_a_run_the_watchdog_already_aborted_is_released_without_an_error(self):
        """ABORTED -> CANCELLED is not an allowed transition; the gate must leave an already aborted run's status alone."""
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=60)
        await gate.waiting()
        ex.status = ExecutionStatus.ABORTED                   # what the watchdog did meanwhile
        ex.cancel_token.cancelled = True
        self.assertFalse(await self._released(gate))          # an exception from the gate would surface here
        self.assertEqual(ex.status, ExecutionStatus.ABORTED)
        self.assertEqual(ex.cancel_reason, "user")

    async def test_a_decision_after_the_cancel_finds_no_pending_approval(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=60)
        token = (await gate.waiting())["approval_token"]
        ex.cancel_token.cancelled = True
        await self._released(gate)
        from core.tools.approval import resolve_approval
        self.assertFalse(await resolve_approval(token, approved=True))     # the prompt is gone: "not found or already resolved"

    async def test_without_a_cancel_the_wait_goes_on_and_an_answer_still_works(self):
        ex = await _execution(_uid("u"))
        gate = _Gate(self, ex, timeout_seconds=60)
        await gate.waiting()
        await asyncio.sleep(2.5)                                           # more than two polls: still waiting
        self.assertFalse(gate.task.done())
        self.assertEqual(ex.status, ExecutionStatus.AWAITING_APPROVAL)
        await gate.answer(True)
        self.assertTrue(await self._released(gate))
        self.assertEqual(ex.cancel_reason, "")

    def test_the_model_is_told_a_cancel_is_not_a_rejection(self):
        from core.tools.dispatcher import _not_approved_message
        msg = _not_approved_message(SimpleNamespace(cancel_reason="user"), "rejected text")
        self.assertIn("cancelled", msg)
        self.assertNotEqual(msg, "rejected text")

    async def test_a_daemon_cancelled_while_it_waits_ends_as_a_cancelled_run_quickly(self):
        from core.daemons.runner import run_daemon
        from core.execution import execution_registry
        from core.tools import approval
        import core.execution.worker as worker_mod

        daemon = _daemon()
        seen = {}

        class _FakeAgent:
            def __init__(self, **kwargs):
                seen["execution"] = kwargs["execution"]

            async def call(self, messages, stream=True):
                await approval.gate_approval(execution=seen["execution"], call_id="c1", tool_name="file_write",
                                             authority="mutating", arguments={"path": "x"}, timeout_seconds=120)
                return
                yield  # pragma: no cover

        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={}), \
             patch("core.providers.usability.check_target", return_value=None), \
             patch("core.mcp.manager.MCPManager") as mcp, \
             patch("core.agent_engine.AgentEngine", new=_FakeAgent), \
             patch.object(approval, "write_gate_marker"), patch.object(approval, "delete_gate_marker"), \
             patch.object(worker_mod, "_CANCEL_WATCH_POLL_SECONDS", 0.1):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            mcp.return_value.register_tools_for_user = AsyncMock()
            task = asyncio.ensure_future(run_daemon(daemon=daemon, execution_id=_uid("exec")))
            for _ in range(100):
                await asyncio.sleep(0.05)
                live = execution_registry.get_latest(daemon.id)
                if live is not None and live.status == ExecutionStatus.AWAITING_APPROVAL:
                    break
            t0 = time.monotonic()
            self.assertTrue(await execution_registry.cancel_latest(daemon.id))        # what POST /daemons/{name}/cancel does
            result = await asyncio.wait_for(task, timeout=15)
            self.assertLess(time.monotonic() - t0, 10)                                # not the 120 s of the wait
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["cancel_reason"], "user")
        self.assertEqual(result["error"], "Cancelled by the user.")
        self.assertEqual(repo.upsert.await_args_list[-1].args[1]["status"], "cancelled")
        self.assertFalse([e for e in execution_registry.list_running_for_user(daemon.user_id) if e.execution_id == live.execution_id])


class TestFinishedDaemonRunSaysFinished(unittest.IsolatedAsyncioTestCase):
    """GET /executions/running reads the in-memory status; a daemon run that ended kept being listed as running."""

    async def _run(self, agent_cls, daemon=None):
        from core.daemons.runner import run_daemon
        from core.execution import execution_registry
        daemon = daemon or _daemon()
        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={}), \
             patch("core.providers.usability.check_target", return_value=None), \
             patch("core.mcp.manager.MCPManager") as mcp, \
             patch("core.agent_engine.AgentEngine", new=agent_cls), \
             patch("core.events_publisher.publish_user_event", new=AsyncMock()):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            mcp.return_value.register_tools_for_user = AsyncMock()
            result = await run_daemon(daemon=daemon, execution_id=_uid("exec"))
        live = execution_registry.get_latest(daemon.id)
        listed = [e.execution_id for e in execution_registry.list_running_for_user(daemon.user_id)]
        return result, live, listed

    async def test_a_completed_run_is_completed_and_not_listed(self):
        class Ok:
            def __init__(self, **kw):
                pass

            async def call(self, messages, stream=True):
                yield MagicMock(type="text", content="done")
        result, live, listed = await self._run(Ok)
        self.assertTrue(result["success"])
        self.assertEqual(live.status, ExecutionStatus.COMPLETED)
        self.assertNotIn(live.execution_id, listed)

    async def test_a_failed_run_is_failed_and_not_listed(self):
        class Boom:
            def __init__(self, **kw):
                pass

            async def call(self, messages, stream=True):
                raise ValueError("broke")
                yield  # pragma: no cover
        result, live, listed = await self._run(Boom)
        self.assertFalse(result["success"])
        self.assertEqual(live.status, ExecutionStatus.FAILED)
        self.assertNotIn(live.execution_id, listed)

    async def test_a_run_that_is_still_going_is_listed_until_it_ends(self):
        from core.execution import execution_registry
        daemon = _daemon()
        seen = {}
        release = asyncio.Event()

        class Slow:
            def __init__(self, **kw):
                pass

            async def call(self, messages, stream=True):
                seen["listed_while_running"] = [e.execution_id for e in execution_registry.list_running_for_user(daemon.user_id)]
                await release.wait()
                yield MagicMock(type="text", content="done")
        task = asyncio.ensure_future(self._run(Slow, daemon))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if "listed_while_running" in seen:
                break
        self.assertEqual(len(seen["listed_while_running"]), 1)
        release.set()
        result, live, listed = await asyncio.wait_for(task, timeout=10)
        self.assertEqual(seen["listed_while_running"], [live.execution_id])
        self.assertNotIn(live.execution_id, listed)

    async def test_a_finished_script_run_is_finished_too(self):
        from core.daemons.scripts import script_registry
        from core.db.models import User
        from core.db.session import AsyncSessionLocal
        user = _uid("u")
        async with AsyncSessionLocal() as db:
            db.add(User(id=user, email=f"{user}@test.local", username=user, password_hash="x"))
            await db.commit()
        await script_registry.save(user, "job.py", "print('x')\n")
        self.addCleanup(script_registry.delete, user, "job.py")
        daemon = _daemon(user_id=user)
        daemon.execution_mode, daemon.script_name = "script", "job.py"

        class Never:
            def __init__(self, **kw):
                raise AssertionError("no model")
        result, live, listed = await self._run(Never, daemon)
        self.assertTrue(result["success"], result["error"])
        self.assertEqual(live.status, ExecutionStatus.COMPLETED)
        self.assertNotIn(live.execution_id, listed)

    def test_the_settle_helper_never_overwrites_a_final_status(self):
        from core.daemons.runner import _settle_in_memory
        for already in (ExecutionStatus.CANCELLED, ExecutionStatus.ABORTED, ExecutionStatus.COMPLETED, ExecutionStatus.FAILED):
            with self.subTest(already=already):
                ex = SimpleNamespace(status=already)
                _settle_in_memory(ex, cancelled=False, success=True)
                self.assertEqual(ex.status, already)
        ex = SimpleNamespace(status=ExecutionStatus.RUNNING)
        _settle_in_memory(ex, cancelled=True, success=False)
        self.assertEqual(ex.status, ExecutionStatus.CANCELLED)
        ex = SimpleNamespace(status=ExecutionStatus.AWAITING_APPROVAL)
        _settle_in_memory(ex, cancelled=False, success=False)
        self.assertEqual(ex.status, ExecutionStatus.FAILED)


# ---------------------------------------------------------------------------------------------------------------------
# 6. Q-17: the approval prompt shows the content being approved
# ---------------------------------------------------------------------------------------------------------------------

_CONTENT_FIELDS = {"content", "body", "system_prompt", "trigger_message", "old_string", "new_string", "message", "data"}


def _free_text_fields(cls):
    schema = getattr(cls, "args_schema", None)
    if schema is None:
        return []
    out = []
    for name, field in schema.model_fields.items():
        ann = str(field.annotation)
        if name in _CONTENT_FIELDS and "str" in ann and "List" not in ann and "list" not in ann:
            out.append(name)
    return out


class TestApprovalPreviewShowsTheContent(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from core.tools.loader import load_all_tools
        load_all_tools()

    def _tools(self):
        from core.tools.registry import DefaultToolRegistry
        from core.tools.base import ToolAuthority
        return {n: c for n, c in DefaultToolRegistry.all().items() if c.authority != ToolAuthority.READ_ONLY}

    def test_every_tool_that_changes_something_and_takes_free_text_shows_enough_of_it(self):
        """A guard: a new mutating tool with a content argument must set approval_preview_max_len (or this fails)."""
        from config.settings import APPROVAL_ARGS_PREVIEW_MAX_LEN, APPROVAL_CONTENT_PREVIEW_MAX_LEN
        self.assertGreater(APPROVAL_CONTENT_PREVIEW_MAX_LEN, APPROVAL_ARGS_PREVIEW_MAX_LEN)
        checked = []
        for name, cls in sorted(self._tools().items()):
            fields = _free_text_fields(cls)
            if not fields:
                continue
            checked.append(name)
            with self.subTest(tool=name, fields=fields):
                limit = getattr(cls, "approval_preview_max_len", None)
                self.assertIsInstance(limit, int, f"{name} has free-text arguments {fields} but shows only the default {APPROVAL_ARGS_PREVIEW_MAX_LEN} characters of them")
                self.assertGreaterEqual(limit, APPROVAL_CONTENT_PREVIEW_MAX_LEN)
        for expected in ("write_file", "edit_file", "project_artifact_write", "memory_store", "create_daemon_config", "script_save", "git_commit"):
            self.assertIn(expected, checked)

    def test_a_file_body_and_an_edit_are_shown_in_full_up_to_the_limit(self):
        from core.tools.approval import build_args_preview
        from core.tools.registry import DefaultToolRegistry
        body = ("line of the file body\n" * 150) + "THE LAST LINE"
        self.assertGreater(len(body), 3000)
        write = DefaultToolRegistry.all()["write_file"]
        shown = build_args_preview({"path": "a.txt", "content": body}, write.approval_preview_max_len)
        self.assertIn("THE LAST LINE", shown)
        self.assertNotIn("truncated", shown)
        edit = DefaultToolRegistry.all()["edit_file"]
        shown = build_args_preview({"path": "a.txt", "old_string": "x" * 10, "new_string": body}, edit.approval_preview_max_len)
        self.assertIn("THE LAST LINE", shown)
        # the control: without the tool's limit the same prompt hides it
        self.assertNotIn("THE LAST LINE", build_args_preview({"path": "a.txt", "content": body}))

    def test_a_longer_value_is_cut_and_the_cut_says_how_long_the_whole_is(self):
        from core.tools.approval import build_args_preview
        from config.settings import APPROVAL_CONTENT_PREVIEW_MAX_LEN
        value = "y" * (APPROVAL_CONTENT_PREVIEW_MAX_LEN + 1234)
        shown = build_args_preview({"content": value}, APPROVAL_CONTENT_PREVIEW_MAX_LEN)
        self.assertIn(f"truncated, {len(value)} characters in all", shown)
        self.assertEqual(shown.count("y"), APPROVAL_CONTENT_PREVIEW_MAX_LEN)
        default = build_args_preview({"content": "z" * 500})
        self.assertIn("truncated, 500 characters in all", default)
        self.assertNotIn("truncated", build_args_preview({"content": "z" * 120}))                # exactly at the limit: whole

    def test_secrets_are_still_redacted_whatever_the_limit(self):
        from core.tools.approval import build_args_preview
        shown = build_args_preview({"api_key": "sk-secret-value", "content": "ok"}, 4000)
        self.assertNotIn("sk-secret-value", shown)
        self.assertIn("<redacted>", shown)

    def test_the_protected_path_prompt_gets_the_tools_limit_too(self):
        from core.tools.dispatcher import _protected_path_denial
        from tools.default.file_tools import WriteFileTool

        async def run():
            ex = SimpleNamespace(user_id=_uid("u"), execution_mode="conversational", project_workspace=None)
            with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=True)) as gate, \
                 patch("core.tools.dispatcher.mark_path_approved", new=AsyncMock()), \
                 patch("core.tools.dispatcher.is_path_approved", new=AsyncMock(return_value=False)):
                await _protected_path_denial(WriteFileTool, "write_file", "c1", ex, ex.user_id, "conv",
                                             {"path": "C:/proj/.env", "content": "KEY=value"})
            return gate
        gate = asyncio.run(run())
        gate.assert_awaited_once()
        self.assertEqual(gate.await_args.kwargs["scope"], "path")
        self.assertEqual(gate.await_args.kwargs["preview_max_len"], WriteFileTool.approval_preview_max_len)

    def test_the_gate_uses_the_limit_it_is_given(self):
        """gate_approval builds the prompt with preview_max_len: the chunk the user's screen gets carries the long value."""
        async def run():
            ex = await _execution(_uid("u"))
            sub = _broker.subscribe_events(ex.user_id)
            from core.tools import approval
            with patch.object(approval, "write_gate_marker"), patch.object(approval, "delete_gate_marker"):
                task = asyncio.ensure_future(approval.gate_approval(
                    execution=ex, call_id="c", tool_name="write_file", authority="mutating",
                    arguments={"path": "a.txt", "content": "w" * 2500 + "END"}, timeout_seconds=30, preview_max_len=4000))
                event = await _next_event(sub, "execution.awaiting_approval")
                chunks = _broker.get_shadow_buffer(ex.execution_id).chunks_from(0)
                await approval.resolve_approval(event["approval_token"], approved=True)
                await task
            _broker.unsubscribe_events(ex.user_id, sub)
            return [c for c in chunks if c.get("type") == "approval_required"][0]
        chunk = asyncio.run(run())
        self.assertIn("END", chunk["args_preview"])
        self.assertNotIn("truncated", chunk["args_preview"])


if __name__ == "__main__":
    unittest.main()
