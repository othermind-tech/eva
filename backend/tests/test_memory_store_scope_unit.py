# tests/test_memory_store_scope_unit.py
"""
A-24 follow-up: where `memory_store` puts an agent entry, and how a project daemon finds the project's memory.

  * An agent entry goes to the run's project scope by default (so the project's conversations see it in their prompt); a
    scope_key the model names wins; with neither (a conversation outside a project) it goes to "assistant", which nothing
    shows automatically, and the result says so.
  * A daemon gets no automatic memory (by design). A daemon linked to a project is told, in its system prompt, the project's
    scope key and how to use it, when its tool list allows a memory tool.
  * The extractor writes agent entries only after plan_execute runs (by design; the comment in core/memory/extractor.py
    explains the pollution it avoids): a pin so it is changed on purpose, not by accident.

Run with:
    pytest tests/test_memory_store_scope_unit.py -v
"""

from __future__ import annotations

import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.db.models import AgentMemoryEntry, User
from core.db.session import AsyncSessionLocal
from core.memory.long_term import LongTermMemoryInjector
from core.memory.scope import project_memory_hint, with_project_memory_hint
from tools.default.memory_tools import MemoryStoreArgs, MemoryStoreTool

BACKEND = Path(__file__).resolve().parent.parent


class _Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user_id = f"st-{uuid.uuid4().hex[:8]}"
        self.project = f"proj-{uuid.uuid4().hex[:6]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user_id, email=f"{self.user_id}@test.local", username=self.user_id, password_hash="x"))
            await db.commit()
        self.session = {"agent_memory_enabled": True, "user_memory_enabled": True}
        patcher = patch("tools.default.memory_tools.get_user_session", side_effect=lambda uid: self.session)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def store(self, project_id, **args):
        tool = MemoryStoreTool()
        tool.execution = SimpleNamespace(user_id=self.user_id, conversation_id="c1", execution_id="e1", parent_project_id=project_id)
        args.setdefault("scope", "agent")
        args.setdefault("content", "use postgres for the database")
        return (await tool.run(args)).result

    async def stored(self):
        from sqlalchemy import select
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(AgentMemoryEntry).where(AgentMemoryEntry.user_id == self.user_id))).scalars().all()
        return [(r.agent_scope_key, r.content) for r in rows]


class TestWhereAnEntryGoes(_Case):
    async def test_in_a_project_it_goes_to_the_projects_scope(self):
        out = await self.store(self.project)
        self.assertEqual((out["stored"], out["scope_key"]), (True, self.project))
        self.assertEqual(await self.stored(), [(self.project, "use postgres for the database")])
        self.assertIn("project's agent memory", out["message"])

    async def test_a_key_the_model_names_wins_over_the_project(self):
        out = await self.store(self.project, scope_key="style-guide")
        self.assertEqual(out["scope_key"], "style-guide")
        self.assertEqual((await self.stored())[0][0], "style-guide")
        self.assertEqual(out["message"], "Entry stored in agent memory.")

    async def test_outside_a_project_with_no_key_it_goes_to_assistant_and_says_it_is_not_shown(self):
        out = await self.store(None)
        self.assertEqual(out["scope_key"], "assistant")
        self.assertIn("not shown automatically", out["message"])
        self.assertIn("memory_recall", out["message"])

    async def test_outside_a_project_a_named_key_is_used(self):
        self.assertEqual((await self.store(None, scope_key="acme"))["scope_key"], "acme")

    async def test_an_empty_or_blank_key_means_not_given(self):
        for blank in ("", "   ", None):
            with self.subTest(key=blank):
                self.assertEqual((await self.store(self.project, scope_key=blank))["scope_key"], self.project)

    async def test_a_key_is_trimmed(self):
        self.assertEqual((await self.store(None, scope_key="  acme  "))["scope_key"], "acme")

    async def test_a_user_fact_ignores_all_of_it(self):
        out = await self.store(self.project, scope="user", content="likes tea", scope_key="whatever")
        self.assertEqual((out["stored"], out["scope"]), (True, "user"))
        self.assertEqual(await self.stored(), [])

    async def test_agent_memory_switched_off_still_refuses(self):
        self.session["agent_memory_enabled"] = False
        out = await self.store(self.project)
        self.assertFalse(out["stored"])
        self.assertEqual(await self.stored(), [])

    async def test_a_run_with_no_execution_context_still_refuses(self):
        tool = MemoryStoreTool()
        out = (await tool.run({"scope": "agent", "content": "x"})).result
        self.assertIn("error", out)

    def test_the_schema_default_is_no_key_and_the_help_says_where_it_goes(self):
        self.assertIsNone(MemoryStoreArgs(scope="agent", content="x").scope_key)
        text = MemoryStoreArgs.model_fields["scope_key"].description
        self.assertIn("project", text)
        self.assertIn("assistant", text)


class TestWhatIsStoredIsSeenByTheProject(_Case):
    """The point of the default: what the model stores in a project turns up in the project's next prompt."""

    async def block(self, scope):
        async with AsyncSessionLocal() as db:
            inj = LongTermMemoryInjector(db=db, user_id=self.user_id, conversation_id="c", session={}, project_id=scope)
            return await inj._agent_block(scope)

    async def test_an_entry_stored_in_a_project_is_in_the_projects_block(self):
        await self.store(self.project, entry_type="decision", content="DECISION: soft delete for invoices")
        self.assertIn("DECISION: soft delete for invoices", await self.block(self.project))

    async def test_an_entry_stored_outside_a_project_is_not_in_any_projects_block(self):
        await self.store(None, content="STRAY NOTE")
        self.assertEqual(await self.block(self.project), "")
        self.assertEqual(await self.stored(), [("assistant", "STRAY NOTE")])               # it is kept, in a bucket nothing injects


class TestTheProjectDaemonHint(unittest.TestCase):
    def test_a_project_daemon_with_all_tools_is_told_the_scope_and_the_calls(self):
        text = project_memory_hint("proj-1", [])
        self.assertIn("`proj-1`", text)
        self.assertIn("`memory_store(scope='agent', ...)` saves there by default", text)
        self.assertIn("memory_recall(scope='agent', scope_key='proj-1'", text)

    def test_the_same_for_a_tool_list_of_none(self):
        self.assertIn("proj-1", project_memory_hint("proj-1", None))

    def test_a_whitelist_with_a_memory_tool_gets_it(self):
        for tools in (["memory_recall"], ["shell", "memory_store"], ("memory_store", "memory_recall")):
            with self.subTest(tools=tools):
                self.assertTrue(project_memory_hint("proj-1", tools))

    def test_a_whitelist_without_a_memory_tool_gets_nothing(self):
        self.assertEqual(project_memory_hint("proj-1", ["shell", "read_file"]), "")

    def test_a_daemon_in_no_project_gets_nothing(self):
        for project in (None, ""):
            self.assertEqual(project_memory_hint(project, []), "")

    def test_the_hint_is_appended_to_the_prompt_after_a_blank_line(self):
        out = with_project_memory_hint("You are a watcher.", "proj-1", [])
        self.assertTrue(out.startswith("You are a watcher.\n\n## Project memory"))
        self.assertIn("`proj-1`", out)

    def test_the_prompt_is_unchanged_when_there_is_no_hint(self):
        self.assertEqual(with_project_memory_hint("You are a watcher.", None, []), "You are a watcher.")
        self.assertEqual(with_project_memory_hint("p", "proj-1", ["shell"]), "p")
        self.assertEqual(with_project_memory_hint("", "proj-1", ["shell"]), "")

    def test_the_runner_uses_it_inside_the_project_block_and_still_has_no_memory_provider(self):
        source = (BACKEND / "core" / "daemons" / "runner.py").read_text(encoding="utf-8")
        call = "daemon_system_prompt = with_project_memory_hint(daemon_system_prompt, daemon.project_id, daemon.tools)"
        self.assertIn(call, source)
        self.assertLess(source.index("if daemon.project_id:"), source.index(call))
        self.assertIn("memory_provider=None", source)


class TestTheExtractorRuleIsPinned(unittest.TestCase):
    def test_agent_entries_are_written_only_after_plan_execute_runs(self):
        source = (BACKEND / "core" / "memory" / "extractor.py").read_text(encoding="utf-8")
        self.assertIn('execution_mode == "plan_execute"', source)
        self.assertIn("Chat (conversational) mode does not produce", source)


if __name__ == "__main__":
    unittest.main()
