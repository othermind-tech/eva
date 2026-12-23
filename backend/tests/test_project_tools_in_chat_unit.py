# tests/test_project_tools_in_chat_unit.py
"""
A-23 (2026-11-18): a chat that belongs to a project gets the project tools.

In plain chat (execution_mode "conversational") the worker keeps only seven tool categories and "project" is not one of them,
so the agent of a chat linked to a project could not use project_artifact_read / project_artifact_write: they were not in the
registry, describe_tool/promote could not reach them (promote() answered False) and the manifest did not list them. A chat with no
project must stay as it was, so the fix is a second condition next to the mode filter:

    mode has a category list without "project"  AND  the conversation has a project  AND  that project is active

(the same condition as the project's context injection: a paused project runs as a standalone chat, an archived one is refused).

Layers tested, no network and no model:
  1. the rule                        worker._wants_project_tools, every combination
  2. the registry                    UserToolRegistry.add_category: what it adds, what it leaves, the progressive-disclosure path
  3. the real worker step            ExecutionWorker._build_session_and_tools on real conversations and projects in the test database

Run with:
    pytest tests/test_project_tools_in_chat_unit.py -v
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from core.db.models import User
from core.db.repository import DBRepo, ProjectRepo
from core.db.session import AsyncSessionLocal
from core.execution.models import ConversationExecution
from core.execution.worker import TOOL_CATEGORIES_BY_MODE, ExecutionWorker, _wants_project_tools
from core.tools.base import ToolBase
from core.tools.user_registry import UserToolRegistry

PROJECT_TOOLS = {"project_artifact_read", "project_artifact_write"}


def _load_tools():
    from core.tools.loader import load_all_tools
    load_all_tools()


# --------------------------------------------------------------------------------------------------------
# 1. the rule
# --------------------------------------------------------------------------------------------------------

class TestTheRule(unittest.TestCase):
    def test_a_chat_in_an_active_project_gets_them(self):
        self.assertTrue(_wants_project_tools("conversational", "p1", "active"))

    def test_a_chat_with_no_project_does_not(self):
        for pid, status in ((None, None), ("", None), (None, "active"), ("", "active")):
            self.assertFalse(_wants_project_tools("conversational", pid, status), (pid, status))

    def test_a_paused_or_archived_or_unknown_project_does_not(self):
        for status in ("paused", "archived", None, "", "deleted", "ACTIVE"):
            self.assertFalse(_wants_project_tools("conversational", "p1", status), status)

    def test_modes_that_already_have_every_category_are_not_touched(self):
        for mode in ("plan_execute", "agent"):
            self.assertIsNone(TOOL_CATEGORIES_BY_MODE.get(mode))
            self.assertFalse(_wants_project_tools(mode, "p1", "active"), mode)

    def test_an_unknown_mode_is_not_touched(self):
        self.assertFalse(_wants_project_tools("daemon", "p1", "active"))
        self.assertFalse(_wants_project_tools("", "p1", "active"))

    def test_a_mode_whose_list_already_has_project_is_not_touched(self):
        with patch.dict(TOOL_CATEGORIES_BY_MODE, {"conversational": set(TOOL_CATEGORIES_BY_MODE["conversational"]) | {"project"}}):
            self.assertFalse(_wants_project_tools("conversational", "p1", "active"))

    def test_the_chat_category_list_still_leaves_project_out(self):
        self.assertNotIn("project", TOOL_CATEGORIES_BY_MODE["conversational"])


# --------------------------------------------------------------------------------------------------------
# 2. the registry
# --------------------------------------------------------------------------------------------------------

class TestAddCategory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _load_tools()

    def chat_registry(self, enabled=None, progressive=True):
        return UserToolRegistry(default_tools=True, enabled_tools=enabled or [], execution_mode="conversational",
                                progressive=progressive, allowed_categories=TOOL_CATEGORIES_BY_MODE["conversational"])

    def test_a_chat_registry_starts_without_the_project_tools(self):
        reg = self.chat_registry()
        self.assertFalse(PROJECT_TOOLS & set(reg.all_tools()))
        self.assertFalse(reg.promote("project_artifact_write"))          # the A-23 symptom: progressive disclosure cannot reach them

    def test_adding_the_category_adds_exactly_the_project_tools(self):
        reg = self.chat_registry()
        before = set(reg.all_tools())
        added = reg.add_category("project")
        self.assertEqual(set(added), PROJECT_TOOLS)
        self.assertEqual(set(reg.all_tools()) - before, PROJECT_TOOLS)

    def test_adding_twice_adds_nothing_the_second_time(self):
        reg = self.chat_registry()
        reg.add_category("project")
        self.assertEqual(reg.add_category("project"), [])

    def test_an_unknown_category_adds_nothing(self):
        reg = self.chat_registry()
        before = dict(reg.all_tools())
        self.assertEqual(reg.add_category("no-such-category"), [])
        self.assertEqual(reg.all_tools(), before)

    def test_other_categories_are_not_touched(self):
        reg = self.chat_registry()
        reg.add_category("project")
        self.assertNotIn("delegate_to_agent", reg.all_tools())            # "delegation" is still left out of chat

    def test_a_tool_that_is_already_there_is_not_replaced(self):
        reg = self.chat_registry()
        sentinel = type("Sentinel", (ToolBase,), {"category": "project", "name": "project_artifact_read"})
        reg.tools["project_artifact_read"] = sentinel
        self.assertEqual(reg.add_category("project"), ["project_artifact_write"])
        self.assertIs(reg.tools["project_artifact_read"], sentinel)

    def test_after_adding_the_tools_can_be_promoted_and_are_then_sent_to_the_model(self):
        reg = self.chat_registry()
        reg.add_category("project")
        self.assertNotIn("project_artifact_write", reg.get_active_tool_classes())      # progressive: listed, not yet active
        self.assertTrue(reg.promote("project_artifact_write"))
        active = reg.get_active_tool_classes()
        self.assertIn("project_artifact_write", active)
        self.assertNotIn("project_artifact_read", active)

    def test_the_manifest_lists_them_after_adding(self):
        from core.execution.worker import _build_manifest
        reg = self.chat_registry()
        self.assertNotIn("project_artifact_write", _build_manifest(reg.all_tools(), "conversational") or "")
        reg.add_category("project")
        block = _build_manifest(reg.all_tools(), "conversational") or ""
        self.assertIn("project_artifact_write", block)
        self.assertIn("project_artifact_read", block)

    def test_a_non_progressive_registry_sends_them_straight_away(self):
        reg = self.chat_registry(progressive=False)
        reg.add_category("project")
        self.assertTrue(PROJECT_TOOLS <= set(reg.get_active_tool_classes()))

    def test_chat_excluded_tools_stay_out_of_a_chat_registry(self):
        reg = self.chat_registry()
        hidden = type("Hidden", (ToolBase,), {"category": "project", "name": "hidden_project_tool", "chat_excluded": True})
        legacy = type("Legacy", (ToolBase,), {"category": "project", "name": "legacy_project_tool", "agent_only": True})
        shown = type("Shown", (ToolBase,), {"category": "project", "name": "shown_project_tool"})
        from core.tools.registry import DefaultToolRegistry
        with patch.object(DefaultToolRegistry, "all", return_value={"hidden_project_tool": hidden, "legacy_project_tool": legacy, "shown_project_tool": shown}):
            added = reg.add_category("project")
        self.assertEqual(added, ["shown_project_tool"])

    def test_a_registry_for_another_mode_does_not_apply_the_chat_exclusion(self):
        reg = UserToolRegistry(default_tools=False, enabled_tools=[], execution_mode="plan_execute", progressive=False)
        hidden = type("Hidden", (ToolBase,), {"category": "project", "name": "hidden_project_tool", "chat_excluded": True})
        from core.tools.registry import DefaultToolRegistry
        with patch.object(DefaultToolRegistry, "all", return_value={"hidden_project_tool": hidden}):
            self.assertEqual(reg.add_category("project"), ["hidden_project_tool"])


# --------------------------------------------------------------------------------------------------------
# 3. the real worker step
# --------------------------------------------------------------------------------------------------------

class TestTheRealWorkerStep(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        _load_tools()

    def setUp(self):
        self.dirs = []
        # The run-time usability gate wants a key for the provider; a throwaway store keeps the real one out of it.
        from providers import credentials
        previous = credentials.set_backend(credentials.MemoryBackend({"OLLAMA_CLOUD_API_KEY": "test-key-not-a-real-credential"}))
        self.addCleanup(credentials.set_backend, previous)

    def tearDown(self):
        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)

    async def _user(self, session_tools=None):
        user_id = f"a23-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
            await DBRepo.upsert_user_preferences(db, user_id, {"provider": "ollama_cloud", "model": "gpt-oss:20b", "tools": session_tools or []})
        return user_id

    async def _project(self, user_id, status="active"):
        workspace = tempfile.mkdtemp(prefix="eva-a23-")
        self.dirs.append(workspace)
        async with AsyncSessionLocal() as db:
            project = await ProjectRepo.create(db, user_id=user_id, name="a23", workspace_path=workspace)
            if status != "active":
                await ProjectRepo.update(db, project_id=project.id, user_id=user_id, updates={"status": status})
        return project.id

    async def _step(self, user_id, project_id=None, mode="conversational"):
        async with AsyncSessionLocal() as db:
            convo = await DBRepo.create_conversation(db, user_id=user_id, title="a23", project_id=project_id)
        execution = ConversationExecution(execution_id=f"ex-{uuid.uuid4().hex[:6]}", conversation_id=convo.id, user_id=user_id,
                                          session_id="s", status=MagicMock(), buffer=MagicMock())
        with patch("core.execution.worker.redis_execution_registry.mark_execution_failed", new=AsyncMock()), \
             patch("core.execution.worker.publish_user_event", new=AsyncMock()):
            bundle = await ExecutionWorker()._build_session_and_tools(
                execution_id=execution.execution_id, execution=execution, conversation_id=convo.id, user_id=user_id, execution_mode=mode)
        return bundle, execution

    async def test_a_chat_in_an_active_project_has_the_project_tools(self):
        user = await self._user()
        bundle, execution = await self._step(user, await self._project(user))
        self.assertTrue(PROJECT_TOOLS <= set(bundle.user_tools.all_tools()))
        self.assertEqual(execution.parent_project_id, bundle.resolved_project_id)         # the tools run against this project

    async def test_they_are_listed_but_not_sent_until_promoted_when_the_session_does_not_name_them(self):
        user = await self._user()
        bundle, _ = await self._step(user, await self._project(user))
        self.assertFalse(PROJECT_TOOLS & set(bundle.user_tools.get_active_tool_classes()))
        self.assertTrue(bundle.user_tools.promote("project_artifact_write"))               # what describe_tool does
        self.assertIn("project_artifact_write", bundle.user_tools.get_active_tool_classes())

    async def test_a_tool_named_in_the_session_is_active_from_the_first_turn(self):
        user = await self._user(session_tools=["project_artifact_write"])
        bundle, _ = await self._step(user, await self._project(user))
        active = set(bundle.user_tools.get_active_tool_classes())
        self.assertIn("project_artifact_write", active)
        self.assertNotIn("project_artifact_read", active)

    async def test_a_chat_with_no_project_is_exactly_as_before(self):
        user = await self._user(session_tools=["project_artifact_write"])
        bundle, execution = await self._step(user, None)
        self.assertFalse(PROJECT_TOOLS & set(bundle.user_tools.all_tools()))
        self.assertNotIn("project_artifact_write", bundle.user_tools.get_active_tool_classes())
        self.assertIsNone(execution.parent_project_id)

    async def test_a_chat_in_a_paused_project_runs_as_a_standalone_chat(self):
        user = await self._user()
        bundle, _ = await self._step(user, await self._project(user, status="paused"))
        self.assertFalse(PROJECT_TOOLS & set(bundle.user_tools.all_tools()))

    async def test_a_chat_in_an_archived_project_is_still_refused(self):
        user = await self._user()
        bundle, _ = await self._step(user, await self._project(user, status="archived"))
        self.assertIsNone(bundle)

    async def test_another_users_project_gives_no_tools(self):
        owner, stranger = await self._user(), await self._user()
        bundle, _ = await self._step(stranger, await self._project(owner))
        self.assertFalse(PROJECT_TOOLS & set(bundle.user_tools.all_tools()))

    async def test_the_other_chat_tools_are_unchanged_by_the_project(self):
        user = await self._user()
        with_project, _ = await self._step(user, await self._project(user))
        without, _ = await self._step(user, None)
        self.assertEqual(set(with_project.user_tools.all_tools()) - PROJECT_TOOLS, set(without.user_tools.all_tools()))

    async def test_plan_execute_keeps_every_tool_with_or_without_a_project(self):
        user = await self._user()
        with_project, _ = await self._step(user, await self._project(user), mode="plan_execute")
        without, _ = await self._step(user, None, mode="plan_execute")
        self.assertTrue(PROJECT_TOOLS <= set(with_project.user_tools.all_tools()))
        self.assertTrue(PROJECT_TOOLS <= set(without.user_tools.all_tools()))        # unchanged: it always had them

    async def test_a_chat_in_a_project_can_use_the_tool_it_was_given(self):
        """End to end for the tool itself: the registry's class runs against the execution's project."""
        user = await self._user()
        project_id = await self._project(user)
        bundle, execution = await self._step(user, project_id)
        from core.project.manager import ProjectManager
        async with AsyncSessionLocal() as db:
            project = await ProjectRepo.get(db, project_id=project_id, user_id=user)
        ProjectManager.init_workspace(user, project_id, name="a23", external_path=project.workspace_path)
        tool = bundle.user_tools.all_tools()["project_artifact_write"]()
        tool.execution = execution
        out = await tool.run({"file": "knowledge", "action": "append", "content": "[NOTE ts=2026-11-18T10:00:00Z] a chat fact"})
        self.assertTrue(out.result["ok"])
        self.assertIn("a chat fact", ProjectManager.read_artifact(user, project_id, "knowledge.eva", workspace_path=project.workspace_path))


if __name__ == "__main__":
    unittest.main()
