# tests/test_chat_submit_unit.py
"""
Q-02: POST /chat, and the pipeline behind it (core/chat/).

The route used to hold the whole submit sequence (400 lines). It is now a thin wrapper over ``core.chat.submit_chat`` and the
modules next to it: guards (provider ready, project active, no run already going), conversation (find or create), prompt
(hooks, then PII redaction), submit (the order of it all).

The first half of this file drives ``chat_endpoint`` the way a request does, on the real test database, replacing only the
broker, the intent router, the execution registry and the provider-usability gate, and patching nothing by module path, so
the same tests ran unchanged against the old 400-line route and the new pipeline: that is what shows the move changed no
behaviour (order of the checks, each status code and message, what is recorded and what is sent on).

The second half is the retry route (``POST /executions/{id}/retry``), which now shares the guards: a retried run keeps the
original message (the worker matches skills from it), is refused while another run of that conversation is going, is refused
in a paused or archived project, and registers in the in-memory registry like any other run.

Run with:
    pytest tests/test_chat_submit_unit.py -v
"""

from __future__ import annotations

import ast
import inspect
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from sqlalchemy import func, select

import config.settings as settings
from api.schemas.requests import ChatRequest
from core.db.models import Conversation, User
from core.db.repository import DBRepo, ProjectRepo
from core.db.session import AsyncSessionLocal
from core.execution import execution_registry
from core.execution.intent_router import intent_router
from core.execution.redis_registry import redis_execution_registry
from core.hooks import HookRunner
from core.hooks.schemas import HookResponse
from core.record import legacy_startup
from core.record.recorder import RecordWriter

# Every live status blocks a new message (or a retry): a second run on the same conversation could bypass the approvals the
# first one is waiting on.
ACTIVE = ("pending", "planning", "awaiting_plan_approval", "running", "verifying", "awaiting_approval", "awaiting_step_extension",
          "awaiting_input")                    # UX-03: the model asked the user a question
FINISHED = ("completed", "failed", "cancelled", "aborted")


class _Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user_id = f"ch-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user_id, email=f"{self.user_id}@test.local", username=self.user_id, password_hash="x"))
            await db.commit()
        self.set_session()
        self.hash = {}                      # the broker's execution:{id} hashes
        self.mapping = {}                   # conversation:{id} -> execution id
        self.broker = MagicMock()
        self.gets = []                      # every conversation -> run lookup, in order
        self.gets_before_route = None       # how many had happened when the router was called

        async def _get(key):
            self.gets.append(key)
            return self.mapping.get(key.split(":", 1)[1])
        self.broker.get = AsyncMock(side_effect=_get)
        self.broker.hget = AsyncMock(side_effect=lambda key, field: self.hash.get(key.split(":", 1)[1], {}).get(field))
        self.calls = []
        self.created = AsyncMock(side_effect=self._create)
        self.enqueue = AsyncMock(side_effect=lambda eid: self.calls.append(("enqueue", eid)))
        self.route = AsyncMock(side_effect=self._route)
        self.plan = SimpleNamespace(ok=True)
        self.mode = "conversational"
        patches = [
            patch.object(redis_execution_registry, "connect", new=AsyncMock(return_value=self.broker)),
            patch.object(redis_execution_registry, "enqueue_job", new=self.enqueue),
            patch.object(execution_registry, "create_execution_record", new=self.created),
            patch.object(intent_router, "route", new=self.route),
            patch("core.providers.usability.plan_run", side_effect=lambda *a, **k: self.plan),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(settings._USER_SESSIONS.pop, self.user_id, None)
        self.addCleanup(legacy_startup.reset_for_tests)

    def set_session(self, **over):
        session = {"provider": "groq", "model": "m", "fallback_chain": [], "tool_hooks": [], "pii_redaction_enabled": False}
        session.update(over)
        settings._USER_SESSIONS[self.user_id] = session

    async def _create(self, **kw):
        self.calls.append(("create", kw))
        return SimpleNamespace(execution_id="ex-1")

    async def _route(self, **kw):
        self.gets_before_route = len(self.gets)
        self.calls.append(("route", kw))
        return SimpleNamespace(value=self.mode)

    async def post(self, message="hello", conversation_id=None, project_id=None, user_id=None):
        from api.chat import chat_endpoint
        async with AsyncSessionLocal() as db:
            return await chat_endpoint(ChatRequest(message=message, conversation_id=conversation_id, project_id=project_id),
                                       auth={"user_id": user_id or self.user_id, "session_id": "sess-1"}, db=db)

    async def rejected(self, **kw):
        with self.assertRaises(HTTPException) as ctx:
            await self.post(**kw)
        return ctx.exception

    async def conversation(self, project_id=None, user_id=None):
        async with AsyncSessionLocal() as db:
            return (await DBRepo.create_conversation(db, user_id=user_id or self.user_id, title="t", project_id=project_id)).id

    async def project(self, status="active"):
        async with AsyncSessionLocal() as db:
            pid = (await ProjectRepo.create(db, user_id=self.user_id, name=f"p-{uuid.uuid4().hex[:5]}", workspace_path=None)).id
            if status != "active":
                await ProjectRepo.update(db, pid, self.user_id, {"status": status})
        return pid

    async def conversation_count(self):
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(func.count()).select_from(Conversation).where(Conversation.user_id == self.user_id))).scalar()

    def records(self, conversation_id):
        return RecordWriter.for_conversation(self.user_id, conversation_id).records()

    def running(self, conversation_id, status, execution_id="ex-old"):
        self.mapping[conversation_id] = execution_id
        self.hash[execution_id] = {"status": status}

    def names(self):
        return [c[0] for c in self.calls]


class TestTheProviderGate(_Case):
    async def test_no_provider_is_424_and_nothing_is_created(self):
        self.set_session(provider="")
        err = await self.rejected()
        self.assertEqual((err.status_code, err.detail["error_code"]), (424, "provider_not_configured"))
        self.assertIn("/set-session", err.detail["message"])
        self.assertEqual(await self.conversation_count(), 0)
        self.assertEqual(self.calls, [])

    async def test_no_model_is_424(self):
        self.set_session(model="")
        self.assertEqual((await self.rejected()).detail["error_code"], "provider_not_configured")

    async def test_a_session_that_was_never_set_is_424(self):
        settings._USER_SESSIONS.pop(self.user_id, None)
        self.assertEqual((await self.rejected()).status_code, 424)

    async def test_an_unusable_provider_is_rejected_with_its_reason_and_status(self):
        problem = SimpleNamespace(status_code=422, reason="not_chat_model", provider="groq", model="m")
        self.plan = SimpleNamespace(ok=False, primary_problem=problem, failure_message=lambda: "no good")
        err = await self.rejected()
        self.assertEqual(err.status_code, 422)
        self.assertEqual(err.detail, {"error_code": "provider_not_usable", "reason": "not_chat_model", "provider": "groq",
                                      "model": "m", "message": "no good"})
        self.assertEqual(await self.conversation_count(), 0)

    async def test_the_plan_is_asked_about_the_session_provider_model_and_fallbacks(self):
        self.set_session(fallback_chain=[{"provider": "x", "model": "y"}])
        with patch("core.providers.usability.plan_run", return_value=self.plan) as plan:
            await self.post()
        plan.assert_called_once_with("groq", "m", [{"provider": "x", "model": "y"}])


class TestFindingTheConversation(_Case):
    async def test_a_new_conversation_is_created_for_the_user_with_the_session(self):
        accepted = await self.post()
        async with AsyncSessionLocal() as db:
            conv = await DBRepo.get_conversation(db, accepted["conversation_id"])
        self.assertEqual((conv.user_id, conv.session_id, conv.project_id), (self.user_id, "sess-1", None))

    async def test_an_existing_conversation_is_reused(self):
        conv = await self.conversation()
        accepted = await self.post(conversation_id=conv)
        self.assertEqual(accepted["conversation_id"], conv)
        self.assertEqual(await self.conversation_count(), 1)

    async def test_an_unknown_conversation_is_400(self):
        err = await self.rejected(conversation_id="no-such-conversation")
        self.assertEqual((err.status_code, err.detail), (400, "Invalid conversation_id"))

    async def test_another_users_conversation_is_400_not_403(self):
        other = f"ch-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=other, email=f"{other}@test.local", username=other, password_hash="x"))
            await db.commit()
        theirs = await self.conversation(user_id=other)
        err = await self.rejected(conversation_id=theirs)
        self.assertEqual((err.status_code, err.detail), (400, "Invalid conversation_id"))
        self.assertEqual(self.records(theirs), [])

    async def test_a_project_id_is_stored_on_the_new_conversation(self):
        pid = await self.project()
        accepted = await self.post(project_id=pid)
        async with AsyncSessionLocal() as db:
            self.assertEqual((await DBRepo.get_conversation(db, accepted["conversation_id"])).project_id, pid)

    async def test_an_empty_project_id_means_no_project(self):
        accepted = await self.post(project_id="")
        async with AsyncSessionLocal() as db:
            self.assertIsNone((await DBRepo.get_conversation(db, accepted["conversation_id"])).project_id)


class TestTheProjectGuards(_Case):
    async def test_an_unknown_project_is_404(self):
        err = await self.rejected(project_id="no-such-project")
        self.assertEqual((err.status_code, err.detail), (404, "Project not found."))
        self.assertEqual(await self.conversation_count(), 0)

    async def test_another_users_project_is_404(self):
        other = f"ch-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=other, email=f"{other}@test.local", username=other, password_hash="x"))
            await db.commit()
            theirs = (await ProjectRepo.create(db, user_id=other, name="theirs", workspace_path=None)).id
        self.assertEqual((await self.rejected(project_id=theirs)).status_code, 404)

    async def test_an_archived_project_takes_no_new_conversation(self):
        err = await self.rejected(project_id=await self.project("archived"))
        self.assertEqual((err.status_code, err.detail), (403, "Cannot start a conversation in an archived project."))
        self.assertEqual(await self.conversation_count(), 0)

    async def test_a_paused_project_takes_no_new_conversation(self):
        err = await self.rejected(project_id=await self.project("paused"))
        self.assertEqual(err.status_code, 403)
        self.assertEqual(err.detail, "Project is paused. Resume it (set status=active) before linking new conversations.")
        self.assertEqual(await self.conversation_count(), 0)

    async def test_a_conversation_in_an_archived_project_takes_no_new_message(self):
        pid = await self.project()
        conv = await self.conversation(project_id=pid)
        async with AsyncSessionLocal() as db:
            await ProjectRepo.update(db, pid, self.user_id, {"status": "archived"})
        err = await self.rejected(conversation_id=conv)
        self.assertEqual((err.status_code, err.detail), (403, "This project is archived. No new messages are allowed."))
        self.assertEqual(self.records(conv), [])

    async def test_a_conversation_in_a_paused_project_takes_no_new_message(self):
        pid = await self.project()
        conv = await self.conversation(project_id=pid)
        async with AsyncSessionLocal() as db:
            await ProjectRepo.update(db, pid, self.user_id, {"status": "paused"})
        err = await self.rejected(conversation_id=conv)
        self.assertEqual(err.status_code, 403)
        self.assertEqual(err.detail, "This project is paused. Resume it (set status=active) before sending new messages.")

    async def test_a_conversation_whose_project_is_gone_still_takes_a_message(self):
        conv = await self.conversation(project_id="deleted-project")
        self.assertEqual((await self.post(conversation_id=conv))["status"], "accepted")


class TestTheActiveRunGuard(_Case):
    async def test_a_run_that_is_going_blocks_the_next_message_for_each_active_status(self):
        for status in ACTIVE:
            with self.subTest(status=status):
                conv = await self.conversation()
                self.running(conv, status)
                err = await self.rejected(conversation_id=conv)
                self.assertEqual(err.status_code, 409)
                self.assertIn(f"(status: {status})", err.detail)
                self.assertIn("A response is already in progress for this conversation", err.detail)
                self.assertEqual(self.records(conv), [])

    async def test_a_finished_run_does_not_block(self):
        for status in FINISHED + ("awaiting_wakeup",):
            with self.subTest(status=status):
                conv = await self.conversation()
                self.running(conv, status)
                self.assertEqual((await self.post(conversation_id=conv))["status"], "accepted")

    async def test_a_plan_execute_run_blocks_in_every_phase_not_only_while_running(self):
        """While a run plans, waits for plan approval, verifies a step or waits for a step-extension answer it is live."""
        for status in ("planning", "awaiting_plan_approval", "verifying", "awaiting_step_extension"):
            with self.subTest(status=status):
                conv = await self.conversation()
                self.running(conv, status)
                err = await self.rejected(conversation_id=conv)
                self.assertEqual(err.status_code, 409)
                self.assertIn(f"(status: {status})", err.detail)
                self.assertEqual(self.records(conv), [])

    async def test_a_status_nobody_has_thought_about_blocks(self):
        """Safe the right way round: only a status known to be finished (or paused cleanly) lets a new run start."""
        conv = await self.conversation()
        self.running(conv, "some_future_status")
        self.assertEqual((await self.rejected(conversation_id=conv)).status_code, 409)

    async def test_every_status_the_enum_has_is_either_blocking_or_known_not_to_be(self):
        from core.chat.guards import ACTIVE_STATUSES, NOT_BLOCKING_STATUSES
        from core.execution.models import ExecutionStatus
        every = {s.value for s in ExecutionStatus}
        self.assertEqual(ACTIVE_STATUSES | NOT_BLOCKING_STATUSES, every)
        self.assertEqual(ACTIVE_STATUSES & NOT_BLOCKING_STATUSES, set())
        self.assertEqual(set(NOT_BLOCKING_STATUSES), set(FINISHED) | {"awaiting_wakeup"})
        self.assertEqual(set(ACTIVE_STATUSES), set(ACTIVE))

    async def test_a_conversation_with_no_run_is_not_blocked(self):
        conv = await self.conversation()
        self.assertEqual((await self.post(conversation_id=conv))["status"], "accepted")

    async def test_a_mapping_to_a_run_the_broker_forgot_is_not_blocked(self):
        conv = await self.conversation()
        self.mapping[conv] = "gone"
        self.assertEqual((await self.post(conversation_id=conv))["status"], "accepted")

    async def test_a_broker_that_cannot_be_asked_lets_the_message_through(self):
        conv = await self.conversation()
        self.broker.get = AsyncMock(side_effect=RuntimeError("broker down"))
        self.assertEqual((await self.post(conversation_id=conv))["status"], "accepted")

    async def test_a_new_conversation_is_never_checked_for_a_run(self):
        """(The check fails open, so a raising broker could not prove this: count the lookups made before routing.)"""
        self.assertEqual((await self.post())["status"], "accepted")
        self.assertEqual(self.gets_before_route, 0)

    async def test_an_existing_conversation_is_checked_for_a_run_before_routing(self):
        conv = await self.conversation()
        await self.post(conversation_id=conv)
        self.assertEqual(self.gets_before_route, 1)

    async def test_the_broker_is_asked_about_the_conversation_then_the_run(self):
        conv = await self.conversation()
        self.running(conv, "completed", "ex-9")
        await self.post(conversation_id=conv)
        self.broker.get.assert_any_call(f"conversation:{conv}")
        self.broker.hget.assert_any_call("execution:ex-9", "status")


class TestThePromptPolicies(_Case):
    async def test_no_hooks_means_the_hook_runner_is_not_called(self):
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock()) as fire:
            await self.post()
        fire.assert_not_called()

    async def test_a_hook_that_blocks_refuses_the_message_with_its_reason(self):
        self.set_session(tool_hooks=[{"event": "prompt_submit"}])
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse.block("not today"))):
            err = await self.rejected(message="drop table")
        self.assertEqual((err.status_code, err.detail), (403, "not today"))
        self.assertEqual(self.calls, [])

    async def test_a_hook_that_blocks_without_a_reason_gets_the_default_text(self):
        self.set_session(tool_hooks=[{"event": "prompt_submit"}])
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse(decision="block", reason=""))):
            self.assertEqual((await self.rejected()).detail, "Message blocked by hook policy.")

    async def test_a_hook_that_allows_lets_it_through_and_is_given_the_context(self):
        hooks = [{"event": "prompt_submit", "command": "x"}]
        self.set_session(tool_hooks=hooks)
        fire = AsyncMock(return_value=HookResponse.allow())
        with patch.object(HookRunner, "fire_prompt_submit", new=fire):
            accepted = await self.post(message="plain")
        self.assertEqual(accepted["status"], "accepted")
        kw = fire.call_args.kwargs
        self.assertEqual((kw["prompt"], kw["hook_definitions"], kw["user_id"], kw["session_id"]), ("plain", hooks, self.user_id, "sess-1"))
        self.assertTrue(kw["workspace_root"])

    async def test_a_blocked_message_is_not_recorded(self):
        conv = await self.conversation()
        self.set_session(tool_hooks=[{"event": "prompt_submit"}])
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse.block("no"))):
            await self.rejected(conversation_id=conv)
        self.assertEqual(self.records(conv), [])

    async def test_pii_is_redacted_before_it_is_recorded_routed_and_sent_on(self):
        self.set_session(pii_redaction_enabled=True)
        with patch("core.security.pii_redactor.redact_pii", return_value=("my mail is <EMAIL>", 1)) as redact:
            accepted = await self.post(message="my mail is a@b.com")
        redact.assert_called_once_with("my mail is a@b.com")
        self.assertEqual([r["canon"]["content"] for r in self.records(accepted["conversation_id"])], ["my mail is <EMAIL>"])
        self.assertEqual(dict(self.calls)["route"]["message"], "my mail is <EMAIL>")
        self.assertEqual(dict(self.calls)["create"]["initial_message"], "my mail is <EMAIL>")

    async def test_pii_redaction_is_off_by_default(self):
        with patch("core.security.pii_redactor.redact_pii") as redact:
            accepted = await self.post(message="my mail is a@b.com")
        redact.assert_not_called()
        self.assertEqual([r["canon"]["content"] for r in self.records(accepted["conversation_id"])], ["my mail is a@b.com"])

    async def test_a_message_with_nothing_to_redact_is_kept_as_typed(self):
        self.set_session(pii_redaction_enabled=True)
        with patch("core.security.pii_redactor.redact_pii", return_value=("same", 0)):
            accepted = await self.post(message="same")
        self.assertEqual(dict(self.calls)["create"]["initial_message"], "same")
        self.assertEqual(accepted["status"], "accepted")

    async def test_the_hook_sees_what_the_user_typed_not_the_redacted_text(self):
        self.set_session(tool_hooks=[{"event": "prompt_submit"}], pii_redaction_enabled=True)
        fire = AsyncMock(return_value=HookResponse.allow())
        with patch.object(HookRunner, "fire_prompt_submit", new=fire), \
             patch("core.security.pii_redactor.redact_pii", return_value=("<X>", 1)):
            await self.post(message="a@b.com")
        self.assertEqual(fire.call_args.kwargs["prompt"], "a@b.com")


class TestRecordingTheMessage(_Case):
    async def test_the_message_is_the_first_record_and_its_id_is_returned(self):
        accepted = await self.post(message="hello record")
        recs = self.records(accepted["conversation_id"])
        self.assertEqual([(r["kind"], r["canon"]["content"], r["turn"]) for r in recs], [("user", "hello record", 1)])
        self.assertEqual(accepted["user_message_id"], recs[0]["id"])

    async def test_a_second_message_is_the_second_turn(self):
        first = await self.post(message="one")
        second = await self.post(message="two", conversation_id=first["conversation_id"])
        self.assertEqual([r["turn"] for r in self.records(second["conversation_id"])], [1, 2])

    async def test_the_conversation_moves_to_the_top_of_the_list(self):
        conv = await self.conversation()
        async with AsyncSessionLocal() as db:
            before = (await DBRepo.get_conversation(db, conv)).updated_at
        await self.post(conversation_id=conv)
        async with AsyncSessionLocal() as db:
            after = (await DBRepo.get_conversation(db, conv)).updated_at
        self.assertTrue(after is not None and (before is None or after >= before))

    async def test_failing_to_bump_the_list_does_not_fail_the_message(self):
        with patch.object(DBRepo, "touch_conversation", new=AsyncMock(side_effect=RuntimeError("db"))):
            self.assertEqual((await self.post())["status"], "accepted")

    async def test_a_conversation_that_failed_the_startup_conversion_is_409(self):
        conv = await self.conversation()
        legacy_startup._UNCONVERTED.add(conv)
        err = await self.rejected(conversation_id=conv)
        self.assertEqual(err.status_code, 409)
        self.assertIn("before the conversation record existed", err.detail)          # the frontend matches on this phrase
        self.assertIn("Start a new conversation.", err.detail)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.records(conv), [])

    async def test_a_refused_first_message_leaves_no_empty_conversation(self):
        self.set_session(tool_hooks=[{"event": "prompt_submit"}])
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse.block("no"))):
            err = await self.rejected(message="refuse me")
        self.assertEqual(err.status_code, 403)
        self.assertEqual(await self.conversation_count(), 0)

    async def test_a_first_message_that_cannot_be_written_leaves_no_empty_conversation_and_no_record(self):
        from core.record import layout
        with patch("core.record.recorder.RecordWriter.user_message", new=AsyncMock(side_effect=OSError("disk"))):
            err = await self.rejected()
        self.assertEqual(err.status_code, 500)
        self.assertEqual(await self.conversation_count(), 0)
        self.assertEqual(self.calls, [])

    async def test_the_record_a_failed_first_write_had_started_is_removed_too(self):
        from core.record import layout
        seen = []

        async def half_written(self_, message, **kw):
            seen.append(self_)
            raise OSError("disk full after the folder was made")
        with patch("core.record.recorder.RecordWriter.user_message", new=half_written), \
             patch.object(layout, "delete_conversation", wraps=layout.delete_conversation) as removed:
            await self.rejected()
        removed.assert_called_once()
        self.assertEqual(removed.call_args.args[0], self.user_id)

    async def test_a_refused_message_in_an_existing_conversation_keeps_the_conversation(self):
        conv = await self.conversation()
        self.set_session(tool_hooks=[{"event": "prompt_submit"}])
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse.block("no"))):
            await self.rejected(conversation_id=conv)
        self.assertEqual(await self.conversation_count(), 1)

    async def test_a_refusal_before_the_conversation_is_made_has_nothing_to_clean_up(self):
        self.set_session(provider="")
        await self.rejected()
        self.assertEqual(await self.conversation_count(), 0)

    async def test_a_failed_clean_up_does_not_hide_the_real_error(self):
        from core.record import layout
        self.set_session(tool_hooks=[{"event": "prompt_submit"}])
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse.block("the real reason"))), \
             patch.object(layout, "delete_conversation", side_effect=OSError("cannot remove")):
            err = await self.rejected()
        self.assertEqual((err.status_code, err.detail), (403, "the real reason"))

    async def test_an_accepted_first_message_keeps_its_conversation(self):
        accepted = await self.post()
        self.assertEqual(await self.conversation_count(), 1)
        self.assertEqual(len(self.records(accepted["conversation_id"])), 1)

    async def test_a_failure_to_write_is_500_and_nothing_is_started(self):
        with patch("core.record.recorder.RecordWriter.user_message", new=AsyncMock(side_effect=OSError("disk"))):
            err = await self.rejected()
        self.assertEqual((err.status_code, err.detail), (500, "Failed to persist user message"))
        self.assertEqual(self.calls, [])


class TestStartingTheRun(_Case):
    async def test_the_answer_is_the_accepted_shape(self):
        accepted = await self.post()
        self.assertEqual(set(accepted), {"conversation_id", "execution_id", "status", "execution_mode", "user_message_id"})
        self.assertEqual((accepted["execution_id"], accepted["status"], accepted["execution_mode"]), ("ex-1", "accepted", "conversational"))

    async def test_the_mode_comes_from_the_router(self):
        self.mode = "plan_execute"
        self.assertEqual((await self.post())["execution_mode"], "plan_execute")
        self.assertEqual(dict(self.calls)["create"]["execution_mode"], "plan_execute")

    async def test_the_router_is_given_the_message_and_the_user(self):
        await self.post(message="route me")
        self.assertEqual(dict(self.calls)["route"], {"message": "route me", "user_id": self.user_id})

    async def test_the_run_is_created_for_this_conversation_and_user(self):
        accepted = await self.post(message="go")
        kw = dict(self.calls)["create"]
        self.assertEqual((kw["conversation_id"], kw["user_id"], kw["session_id"], kw["initial_message"]),
                         (accepted["conversation_id"], self.user_id, "sess-1", "go"))

    async def test_the_steps_run_in_order_and_the_job_is_the_created_run(self):
        await self.post()
        self.assertEqual(self.names(), ["route", "create", "enqueue"])
        self.assertEqual(self.calls[-1], ("enqueue", "ex-1"))

    async def test_a_broker_that_cannot_be_read_for_the_diagnostic_does_not_stop_a_new_conversation(self):
        redis_execution_registry.connect.side_effect = RuntimeError("broker down")
        self.assertEqual((await self.post())["status"], "accepted")

    async def test_the_order_of_the_checks(self):
        """Several things wrong at once: the first check in the pipeline is the one that answers."""
        pid = await self.project("archived")
        conv = await self.conversation(project_id=pid)
        self.running(conv, "running")
        self.set_session(tool_hooks=[{"event": "prompt_submit"}])
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse.block("no"))):
            # project archived beats a run in progress
            self.assertEqual((await self.rejected(conversation_id=conv)).status_code, 403)
            async with AsyncSessionLocal() as db:
                await ProjectRepo.update(db, pid, self.user_id, {"status": "active"})
            # a run in progress beats the hook
            self.assertEqual((await self.rejected(conversation_id=conv)).status_code, 409)
            self.running(conv, "completed")
            # then the hook
            self.assertEqual((await self.rejected(conversation_id=conv)).detail, "no")
            # and the provider gate beats all of it
            self.set_session(provider="", tool_hooks=[{"event": "prompt_submit"}])
            self.assertEqual((await self.rejected(conversation_id=conv)).status_code, 424)


class TestTheRouteIsThin(unittest.TestCase):
    def test_the_route_is_a_few_lines(self):
        import api.chat as chat
        source = inspect.getsource(chat.chat_endpoint)
        body = [l for l in source.splitlines() if l.strip() and not l.strip().startswith("#")]
        self.assertLessEqual(len(body), 30, "the route handler must stay at 30 lines or fewer (Q-02)")

    def test_the_route_module_has_no_business_logic_imports(self):
        import api.chat as chat
        tree = ast.parse(inspect.getsource(chat))
        imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        for banned in ("core.execution.redis_registry", "core.hooks", "core.db.repository", "core.record.recorder"):
            self.assertNotIn(banned, imported, f"{banned} belongs in core/chat, not in the route")

    def test_a_chat_request_has_no_memory_scope_field(self):
        """The dead per-request agent_scope_key was removed: a conversation's agent-memory scope is its project."""
        from api.schemas.requests import ChatRequest
        self.assertNotIn("agent_scope_key", ChatRequest.model_fields)
        self.assertEqual(ChatRequest(message="m", agent_scope_key="x").model_dump().get("agent_scope_key"), None)   # extra is ignored

    def test_the_route_keeps_its_contract(self):
        import api.chat as chat
        from api.schemas.responses import ChatAcceptedResponse
        from core.auth.dependencies import get_chat_auth
        route = next(r for r in chat.router.routes if r.path == "/chat")
        self.assertEqual((set(route.methods), route.response_model), ({"POST"}, ChatAcceptedResponse))
        self.assertIs(inspect.signature(chat.chat_endpoint).parameters["auth"].default.dependency, get_chat_auth)


# ---------------------------------------------------------------------------------------------------------------------
# POST /executions/{id}/retry
#
# These use the REAL in-memory broker and the REAL execution registry (only the job queue is replaced): the bugs they pin
# lived in how those two cooperate, which a mock of either would hide.
# ---------------------------------------------------------------------------------------------------------------------

class _RetryCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user_id = f"rt-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user_id, email=f"{self.user_id}@test.local", username=self.user_id, password_hash="x"))
            await db.commit()
        settings._USER_SESSIONS[self.user_id] = {"provider": "groq", "model": "m", "fallback_chain": [], "tool_hooks": [],
                                                  "pii_redaction_enabled": False}
        self.addCleanup(settings._USER_SESSIONS.pop, self.user_id, None)
        self.plan = SimpleNamespace(ok=True)
        self.enqueued = []
        for p in (patch.object(redis_execution_registry, "enqueue_job", new=AsyncMock(side_effect=self.enqueued.append)),
                  patch("core.providers.usability.plan_run", side_effect=lambda *a, **k: self.plan)):
            p.start()
            self.addCleanup(p.stop)

    async def conversation(self, project_id=None):
        async with AsyncSessionLocal() as db:
            return (await DBRepo.create_conversation(db, user_id=self.user_id, title="t", project_id=project_id)).id

    async def project(self, status):
        async with AsyncSessionLocal() as db:
            pid = (await ProjectRepo.create(db, user_id=self.user_id, name=f"p-{uuid.uuid4().hex[:5]}", workspace_path=None)).id
            await ProjectRepo.update(db, pid, self.user_id, {"status": status})
        return pid

    async def execution(self, conversation_id, status="failed", message="the original question", mode="plan_execute",
                        user_id=None):
        """A run as chat makes it (through the registry), then moved to ``status`` the way the worker would."""
        run = await execution_registry.create_execution_record(
            conversation_id=conversation_id, user_id=user_id or self.user_id, session_id="sess-1", execution_mode=mode,
            initial_message=message)
        if status != "pending":
            broker = await redis_execution_registry.connect()
            await broker.hset(f"execution:{run.execution_id}", "status", status)
        return run.execution_id

    async def retry(self, execution_id, user_id=None):
        from api.executions import retry_execution
        auth = {"user_id": user_id or self.user_id, "session_id": "sess-1"}
        async with AsyncSessionLocal() as db:
            if "db" in inspect.signature(retry_execution).parameters:
                return await retry_execution(execution_id, auth=auth, db=db)
            return await retry_execution(execution_id, auth=auth)

    async def refused(self, execution_id, **kw):
        with self.assertRaises(HTTPException) as ctx:
            await self.retry(execution_id, **kw)
        return ctx.exception

    async def hash_of(self, execution_id):
        return await (await redis_execution_registry.connect()).hgetall(f"execution:{execution_id}")


class TestRetryBasics(_RetryCase):
    async def test_a_failed_aborted_or_cancelled_run_is_retried_as_a_new_run(self):
        for status in ("failed", "aborted", "cancelled"):
            with self.subTest(status=status):
                conv = await self.conversation()
                original = await self.execution(conv, status)
                out = await self.retry(original)
                self.assertNotEqual(out.new_execution_id, original)
                self.assertEqual((out.original_execution_id, out.conversation_id, out.execution_mode), (original, conv, "plan_execute"))
                self.assertEqual(self.enqueued[-1], out.new_execution_id)

    async def test_an_unknown_run_is_404_and_another_users_is_403(self):
        self.assertEqual((await self.refused("no-such-run")).status_code, 404)
        other = f"rt-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=other, email=f"{other}@test.local", username=other, password_hash="x"))
            await db.commit()
        theirs = await self.execution(await self.conversation(), "failed", user_id=other)
        self.assertEqual((await self.refused(theirs)).status_code, 403)

    async def test_a_run_that_is_not_finished_badly_is_409(self):
        for status in ("completed", "pending", "running", "awaiting_approval", "planning"):
            with self.subTest(status=status):
                original = await self.execution(await self.conversation(), status)
                self.assertEqual((await self.refused(original)).status_code, 409)
        self.assertEqual(self.enqueued, [])

    async def test_the_new_run_is_pending_in_the_broker_for_the_same_conversation_session_and_user(self):
        conv = await self.conversation()
        out = await self.retry(await self.execution(conv))
        h = await self.hash_of(out.new_execution_id)
        self.assertEqual((h["conversation_id"], h["session_id"], h["user_id"], h["status"], h["execution_mode"]),
                         (conv, "sess-1", self.user_id, "pending", "plan_execute"))

    async def test_the_original_run_is_left_as_it_was(self):
        original = await self.execution(await self.conversation(), "failed")
        await self.retry(original)
        self.assertEqual((await self.hash_of(original))["status"], "failed")

    async def test_the_conversation_now_points_at_the_new_run(self):
        conv = await self.conversation()
        out = await self.retry(await self.execution(conv))
        self.assertEqual(await (await redis_execution_registry.connect()).get(f"conversation:{conv}"), out.new_execution_id)


class TestRetryKeepsTheOriginalMessage(_RetryCase):
    """The worker picks the skills for a run by matching the message in the run's broker hash (``initial_message``)."""

    async def test_the_retried_run_carries_the_original_message(self):
        out = await self.retry(await self.execution(await self.conversation(), message="debug the failing login"))
        self.assertEqual((await self.hash_of(out.new_execution_id)).get("initial_message"), "debug the failing login")

    async def test_the_worker_reads_the_message_from_that_field(self):
        """If the worker stops reading it, the test above stops mattering; this keeps the two honest."""
        import core.execution.worker as worker
        self.assertIn('data.get("initial_message")', inspect.getsource(worker))

    async def test_a_run_with_no_message_is_retried_without_one(self):
        out = await self.retry(await self.execution(await self.conversation(), message=None))
        self.assertNotIn("initial_message", await self.hash_of(out.new_execution_id))


class TestRetryRegistersTheRun(_RetryCase):
    """Before the worker picks the run up, cancel and 'running' must already see it (they read the in-memory registry)."""

    async def test_the_new_run_is_in_the_registry_as_pending(self):
        conv = await self.conversation()
        out = await self.retry(await self.execution(conv))
        latest = execution_registry.get_latest(conv)
        self.assertEqual((latest.execution_id, latest.status.value), (out.new_execution_id, "pending"))

    async def test_the_new_run_is_listed_as_running_work_for_the_app_close_warning(self):
        out = await self.retry(await self.execution(await self.conversation()))
        self.assertIn(out.new_execution_id, [e.execution_id for e in execution_registry.list_running_for_user(self.user_id)])

    async def test_a_cancel_before_the_worker_starts_reaches_the_retried_run(self):
        conv = await self.conversation()
        out = await self.retry(await self.execution(conv))
        self.assertTrue(await execution_registry.cancel_latest(conv))
        self.assertEqual((await self.hash_of(out.new_execution_id))["status"], "cancelled")

    async def test_the_workers_own_object_replaces_it_when_the_run_starts(self):
        from core.execution.models import ConversationExecution, ExecutionStatus
        conv = await self.conversation()
        out = await self.retry(await self.execution(conv))
        live = ConversationExecution(execution_id=out.new_execution_id, conversation_id=conv, user_id=self.user_id,
                                     session_id="sess-1", status=ExecutionStatus.PENDING, buffer=None)
        execution_registry.attach(live)
        self.assertIs(execution_registry.get_latest(conv), live)


class TestRetryChecksTheProvider(_RetryCase):
    """A retry runs on the user's CURRENT session, so it is refused up front (as POST /chat does) when that session cannot run."""

    async def test_no_provider_is_a_424_and_nothing_is_queued(self):
        original = await self.execution(await self.conversation(), "failed")
        settings._USER_SESSIONS[self.user_id]["provider"] = ""
        err = await self.refused(original)
        self.assertEqual((err.status_code, err.detail["error_code"]), (424, "provider_not_configured"))
        self.assertEqual(self.enqueued, [])

    async def test_no_model_is_a_424(self):
        original = await self.execution(await self.conversation(), "failed")
        settings._USER_SESSIONS[self.user_id]["model"] = ""
        self.assertEqual((await self.refused(original)).status_code, 424)

    async def test_an_unusable_provider_is_refused_with_its_reason(self):
        original = await self.execution(await self.conversation(), "failed")
        problem = SimpleNamespace(status_code=422, reason="not_chat_model", provider="groq", model="m")
        self.plan = SimpleNamespace(ok=False, primary_problem=problem, failure_message=lambda: "no good")
        err = await self.refused(original)
        self.assertEqual((err.status_code, err.detail["error_code"], err.detail["reason"]), (422, "provider_not_usable", "not_chat_model"))

    async def test_the_provider_of_the_original_run_does_not_matter_only_the_current_session(self):
        conv = await self.conversation()
        original = await self.execution(conv, "failed")
        settings._USER_SESSIONS[self.user_id].update(provider="ollama_cloud", model="other")
        self.assertTrue((await self.retry(original)).new_execution_id)

    async def test_the_provider_is_checked_before_the_conversation(self):
        original = await self.execution("deleted-conversation", "failed")
        settings._USER_SESSIONS[self.user_id]["provider"] = ""
        self.assertEqual((await self.refused(original)).status_code, 424)

    async def test_a_session_that_was_never_set_is_a_424(self):
        original = await self.execution(await self.conversation(), "failed")
        settings._USER_SESSIONS.pop(self.user_id, None)
        self.assertEqual((await self.refused(original)).status_code, 424)

    async def test_a_ready_session_retries_as_before(self):
        self.assertTrue((await self.retry(await self.execution(await self.conversation(), "failed"))).new_execution_id)


class TestRetryGuards(_RetryCase):
    async def test_a_retry_is_refused_while_another_run_of_the_conversation_is_going(self):
        for status in ACTIVE:
            with self.subTest(status=status):
                conv = await self.conversation()
                original = await self.execution(conv, "failed")
                await self.execution(conv, status)                        # a newer run, now the conversation's latest
                before = len(self.enqueued)
                err = await self.refused(original)
                self.assertEqual(err.status_code, 409)
                self.assertIn(f"(status: {status})", err.detail)
                self.assertTrue(err.detail.endswith("before retrying."))
                self.assertEqual(len(self.enqueued), before)

    async def test_a_refused_retry_creates_nothing(self):
        conv = await self.conversation()
        original = await self.execution(conv, "failed")
        newer = await self.execution(conv, "running")
        await self.refused(original)
        self.assertEqual(await (await redis_execution_registry.connect()).get(f"conversation:{conv}"), newer)

    async def test_a_retry_is_allowed_when_the_latest_run_is_the_original_and_it_is_finished(self):
        conv = await self.conversation()
        out = await self.retry(await self.execution(conv, "failed"))
        self.assertTrue(out.new_execution_id)

    async def test_a_retry_in_an_archived_project_is_refused(self):
        pid = await self.project("active")
        conv = await self.conversation(project_id=pid)
        original = await self.execution(conv, "failed")
        async with AsyncSessionLocal() as db:
            await ProjectRepo.update(db, pid, self.user_id, {"status": "archived"})
        err = await self.refused(original)
        self.assertEqual((err.status_code, err.detail), (403, "This project is archived. A run cannot be retried."))
        self.assertEqual(self.enqueued, [])

    async def test_a_retry_in_a_paused_project_is_refused(self):
        pid = await self.project("active")
        conv = await self.conversation(project_id=pid)
        original = await self.execution(conv, "failed")
        async with AsyncSessionLocal() as db:
            await ProjectRepo.update(db, pid, self.user_id, {"status": "paused"})
        err = await self.refused(original)
        self.assertEqual((err.status_code, err.detail),
                         (403, "This project is paused. Resume it (set status=active) before retrying."))

    async def test_a_retry_in_an_active_project_is_allowed(self):
        conv = await self.conversation(project_id=await self.project("active"))
        self.assertTrue((await self.retry(await self.execution(conv, "failed"))).new_execution_id)

    async def test_a_retry_whose_conversation_is_gone_is_a_404_with_an_error_code(self):
        original = await self.execution("deleted-conversation", "failed")
        err = await self.refused(original)
        self.assertEqual(err.status_code, 404)
        self.assertEqual(err.detail["error_code"], "conversation_not_found")
        self.assertIn("no longer exists", err.detail["message"])
        self.assertEqual(self.enqueued, [])

    async def test_a_retry_of_a_conversation_that_was_deleted_after_the_run_is_a_404(self):
        conv = await self.conversation()
        original = await self.execution(conv, "failed")
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, conv)
        self.assertEqual((await self.refused(original)).detail["error_code"], "conversation_not_found")

    async def test_a_retry_of_another_users_conversation_is_the_same_404(self):
        """The run's own user is checked first (403); this covers a conversation that now belongs to someone else."""
        other = f"rt-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=other, email=f"{other}@test.local", username=other, password_hash="x"))
            await db.commit()
            theirs = (await DBRepo.create_conversation(db, user_id=other, title="t")).id
        original = await self.execution(theirs, "failed")           # a run of mine on a conversation that is not mine
        self.assertEqual((await self.refused(original)).detail["error_code"], "conversation_not_found")

    async def test_the_run_is_checked_for_ownership_before_the_conversation(self):
        original = await self.execution("deleted-conversation", "failed")
        other = f"rt-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=other, email=f"{other}@test.local", username=other, password_hash="x"))
            await db.commit()
        self.assertEqual((await self.refused(original, user_id=other)).status_code, 403)

    async def test_a_broker_that_cannot_be_asked_does_not_stop_the_retry(self):
        conv = await self.conversation()
        original = await self.execution(conv, "failed")
        real = await redis_execution_registry.connect()
        broken = MagicMock()
        broken.get = AsyncMock(side_effect=RuntimeError("down"))              # the guard's question fails ...
        broken.hgetall = real.hgetall                                          # ... the rest of the broker still works
        with patch.object(redis_execution_registry, "connect", new=AsyncMock(return_value=broken)):
            self.assertTrue((await self.retry(original)).new_execution_id)


# ---------------------------------------------------------------------------------------------------------------------
# The modules on their own, and the layout
# ---------------------------------------------------------------------------------------------------------------------

class TestTheModules(unittest.IsolatedAsyncioTestCase):
    def test_a_rejection_carries_the_status_and_the_detail(self):
        from core.chat.errors import ChatRejected
        r = ChatRejected(409, {"error_code": "x"})
        self.assertEqual((r.status_code, r.detail), (409, {"error_code": "x"}))
        self.assertIn("409", str(r))

    def test_the_blocking_statuses_are_every_live_one(self):
        from core.chat.guards import ACTIVE_STATUSES
        self.assertEqual(set(ACTIVE_STATUSES), set(ACTIVE))

    async def test_a_conversation_without_a_project_is_never_blocked_by_the_project_check(self):
        from core.chat.guards import ensure_project_accepts_messages
        await ensure_project_accepts_messages(MagicMock(), SimpleNamespace(project_id=None), "u")
        await ensure_project_accepts_messages(MagicMock(), SimpleNamespace(), "u")

    async def test_the_project_is_looked_up_for_the_owner_only(self):
        from core.chat import guards
        with patch.object(guards.ProjectRepo, "get", new=AsyncMock(return_value=SimpleNamespace(status="active"))) as get:
            await guards.ensure_project_accepts_messages("db", SimpleNamespace(project_id="p1"), "u1")
        get.assert_awaited_once_with("db", project_id="p1", user_id="u1")

    async def test_prompt_policies_leave_a_plain_message_alone(self):
        from core.chat.prompt import apply_prompt_policies
        out = await apply_prompt_policies("hi", user_id="u", session_id="s", conversation_id="c", session={})
        self.assertEqual(out, "hi")

    def test_the_conversation_record_check_ignores_a_new_conversation(self):
        from core.chat.conversation import ensure_conversation_has_a_record
        legacy_startup._UNCONVERTED.add("c-new")
        self.addCleanup(legacy_startup.reset_for_tests)
        ensure_conversation_has_a_record("c-new", existing=False)
        from core.chat.errors import ChatRejected
        with self.assertRaises(ChatRejected):
            ensure_conversation_has_a_record("c-new", existing=True)


class TestTheLayout(unittest.TestCase):
    CHAT = __import__("pathlib").Path(__file__).resolve().parent.parent / "core" / "chat"

    def imports(self, name):
        tree = ast.parse((self.CHAT / name).read_text(encoding="utf-8"))
        out = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                out.add(node.module)
            elif isinstance(node, ast.Import):
                out.update(a.name for a in node.names)
        return out

    def test_the_package_is_the_five_modules_and_nothing_else(self):
        names = {p.name for p in self.CHAT.glob("*.py")}
        self.assertEqual(names, {"__init__.py", "errors.py", "guards.py", "conversation.py", "prompt.py", "submit.py"})

    def test_nothing_in_core_chat_imports_the_api_layer(self):
        for path in self.CHAT.glob("*.py"):
            for module in self.imports(path.name):
                self.assertFalse(module == "api" or module.startswith("api."), f"{path.name} imports {module}")

    def test_a_guard_does_not_pull_in_the_pipeline(self):
        """api/executions.py imports guards; that must not drag in submit (and its imports)."""
        for name in ("guards.py", "errors.py", "conversation.py", "prompt.py"):
            self.assertNotIn("core.chat.submit", self.imports(name), name)

    def test_the_pipeline_is_only_the_order_of_the_steps(self):
        """The rules live in the other modules: the pipeline must not repeat them."""
        source = (self.CHAT / "submit.py").read_text(encoding="utf-8")
        for repeated in ("raise ChatRejected(40", "raise ChatRejected(42", "status_code=40", "ProjectRepo", "HookRunner"):
            self.assertNotIn(repeated, source)

    def test_the_retry_route_uses_the_shared_guards_and_the_registry(self):
        import api.executions as executions
        source = inspect.getsource(executions.retry_execution)
        for needed in ("check_provider_ready", "ensure_conversation_exists", "ensure_no_active_execution",
                       "ensure_project_accepts_messages", "execution_registry.create_execution_record", 'data.get("initial_message")'):
            self.assertIn(needed, source)
        self.assertNotIn("redis_execution_registry.create_execution(", source,
                         "retry must register the run in the registry, not write the broker alone")

    def test_both_routes_use_the_same_guard_function(self):
        import api.executions as executions
        from core.chat import guards
        self.assertIs(executions.ensure_no_active_execution, guards.ensure_no_active_execution)
        self.assertIs(executions.ensure_project_accepts_messages, guards.ensure_project_accepts_messages)


# ---------------------------------------------------------------------------------------------------------------------
# Over HTTP: the real routers, the real database dependency, a real request. Only the login is replaced.
# ---------------------------------------------------------------------------------------------------------------------

class TestOverHttp(unittest.TestCase):
    """What the client actually sees: the status, and the JSON body each refusal comes back as."""

    def setUp(self):
        import asyncio
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api import chat as chat_api, executions as executions_api
        from core.auth.dependencies import get_chat_auth, get_current_auth

        self.run = asyncio.run
        self.user_id = f"ht-{uuid.uuid4().hex[:8]}"

        async def seed():
            async with AsyncSessionLocal() as db:
                db.add(User(id=self.user_id, email=f"{self.user_id}@test.local", username=self.user_id, password_hash="x"))
                await db.commit()
        self.run(seed())
        settings._USER_SESSIONS[self.user_id] = {"provider": "groq", "model": "m", "fallback_chain": [], "tool_hooks": [],
                                                  "pii_redaction_enabled": False}
        self.addCleanup(settings._USER_SESSIONS.pop, self.user_id, None)

        app = FastAPI()
        app.include_router(chat_api.router)
        app.include_router(executions_api.router)
        who = lambda: {"user_id": self.user_id, "session_id": "sess-1"}
        app.dependency_overrides[get_chat_auth] = who
        app.dependency_overrides[get_current_auth] = who

        self.enqueued = []
        for p in (patch.object(redis_execution_registry, "enqueue_job", new=AsyncMock(side_effect=self.enqueued.append)),
                  patch.object(intent_router, "route", new=AsyncMock(return_value=SimpleNamespace(value="conversational"))),
                  patch("core.providers.usability.plan_run", return_value=SimpleNamespace(ok=True))):
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def conversation(self):
        async def make():
            async with AsyncSessionLocal() as db:
                return (await DBRepo.create_conversation(db, user_id=self.user_id, title="t")).id
        return self.run(make())

    def execution(self, conversation_id, status):
        async def make():
            run = await execution_registry.create_execution_record(
                conversation_id=conversation_id, user_id=self.user_id, session_id="sess-1", execution_mode="conversational",
                initial_message="the question")
            await (await redis_execution_registry.connect()).hset(f"execution:{run.execution_id}", "status", status)
            return run.execution_id
        return self.run(make())

    def test_a_message_is_accepted_with_the_response_the_frontend_reads(self):
        body = self.client.post("/chat", json={"message": "hello over http"})
        self.assertEqual(body.status_code, 200)       # the route has never set 202, the docstring says so: pinned as it is
        out = body.json()
        self.assertEqual(set(out), {"conversation_id", "execution_id", "status", "execution_mode", "user_message_id"})
        self.assertEqual((out["status"], out["execution_mode"]), ("accepted", "conversational"))
        self.assertEqual(self.enqueued, [out["execution_id"]])

    def test_no_provider_is_a_424_with_the_error_code_in_the_body(self):
        settings._USER_SESSIONS[self.user_id]["provider"] = ""
        r = self.client.post("/chat", json={"message": "hi"})
        self.assertEqual(r.status_code, 424)
        self.assertEqual(r.json()["detail"]["error_code"], "provider_not_configured")

    def test_an_unknown_conversation_is_a_400_with_a_plain_string_detail(self):
        r = self.client.post("/chat", json={"message": "hi", "conversation_id": "nope"})
        self.assertEqual((r.status_code, r.json()), (400, {"detail": "Invalid conversation_id"}))

    def test_a_run_in_progress_is_a_409_with_the_wording_the_frontend_shows(self):
        conv = self.conversation()
        self.execution(conv, "running")
        r = self.client.post("/chat", json={"message": "hi", "conversation_id": conv})
        self.assertEqual(r.status_code, 409)
        self.assertIn("A response is already in progress", r.json()["detail"])

    def test_a_blocking_hook_is_a_403_with_its_reason(self):
        settings._USER_SESSIONS[self.user_id]["tool_hooks"] = [{"event": "prompt_submit"}]
        with patch.object(HookRunner, "fire_prompt_submit", new=AsyncMock(return_value=HookResponse.block("not allowed"))):
            r = self.client.post("/chat", json={"message": "hi"})
        self.assertEqual((r.status_code, r.json()), (403, {"detail": "not allowed"}))

    def test_a_message_that_is_not_valid_is_a_422_before_the_pipeline_is_reached(self):
        self.assertEqual(self.client.post("/chat", json={}).status_code, 422)

    def test_retry_with_no_provider_is_a_424_with_the_error_code(self):
        original = self.execution(self.conversation(), "failed")
        settings._USER_SESSIONS[self.user_id]["provider"] = ""
        r = self.client.post(f"/executions/{original}/retry")
        self.assertEqual(r.status_code, 424)
        self.assertEqual(r.json()["detail"]["error_code"], "provider_not_configured")

    def test_retry_of_an_unknown_run_is_a_404(self):
        r = self.client.post("/executions/no-such-run/retry")
        self.assertEqual((r.status_code, r.json()), (404, {"detail": "Execution not found"}))

    def test_retry_gets_a_database_session_from_the_app_and_answers_with_the_new_run(self):
        conv = self.conversation()
        original = self.execution(conv, "failed")
        r = self.client.post(f"/executions/{original}/retry")
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertEqual((out["original_execution_id"], out["conversation_id"], out["execution_mode"]), (original, conv, "conversational"))
        self.assertEqual(self.enqueued, [out["new_execution_id"]])

    def test_retry_of_a_deleted_conversation_is_a_404_with_an_error_code(self):
        original = self.execution("deleted-conversation", "failed")
        r = self.client.post(f"/executions/{original}/retry")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["detail"]["error_code"], "conversation_not_found")

    def test_a_chat_during_plan_approval_is_a_409(self):
        conv = self.conversation()
        self.execution(conv, "awaiting_plan_approval")
        r = self.client.post("/chat", json={"message": "meanwhile", "conversation_id": conv})
        self.assertEqual(r.status_code, 409)
        self.assertIn("(status: awaiting_plan_approval)", r.json()["detail"])

    def test_retry_while_another_run_is_going_is_a_409(self):
        conv = self.conversation()
        original = self.execution(conv, "failed")
        self.execution(conv, "running")
        r = self.client.post(f"/executions/{original}/retry")
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.json()["detail"].endswith("before retrying."))
        self.assertEqual(self.enqueued, [])

    def test_a_chat_after_a_retry_is_blocked_by_the_retried_run(self):
        """The retried run is registered and mapped like any other, so the next message sees it as the one going."""
        conv = self.conversation()
        original = self.execution(conv, "failed")
        self.assertEqual(self.client.post(f"/executions/{original}/retry").status_code, 200)
        r = self.client.post("/chat", json={"message": "again", "conversation_id": conv})
        self.assertEqual(r.status_code, 409)
        self.assertIn("(status: pending)", r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
