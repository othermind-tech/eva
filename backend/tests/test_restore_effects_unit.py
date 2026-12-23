# tests/test_restore_effects_unit.py
"""
TR-09: effects. Every tool that changes state says what it changes (registration fails otherwise), a call writes an `effect`
record, the entities EVA keeps (daemons, agent definitions, memory, wakeups, processes, RAG) are undone by handlers, and what
cannot be undone is carried across a rewind as a neutral ledger.

Run with:
    pytest tests/test_restore_effects_unit.py -v
"""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import BaseModel

from core.record import view
from core.restore import effects, ledger, service, undo
from core.restore.effects import EffectDeclarationError, check_declaration
from core.tools.base import ToolAuthority, ToolBase, ToolResult
from tests.restore_support import RestoreEnv


# ---------------------------------------------------------------------------------------------------------
# the registry check
# ---------------------------------------------------------------------------------------------------------

def _tool(authority=ToolAuthority.MUTATING, **attrs):
    return type("T", (ToolBase,), {"authority": authority, "name": "t", **attrs})


class TestRegistryCheck(unittest.TestCase):
    def test_a_read_only_tool_needs_nothing(self):
        check_declaration(_tool(ToolAuthority.READ_ONLY))

    def test_a_mutating_tool_without_effects_is_refused(self):
        with self.assertRaises(EffectDeclarationError) as ctx:
            check_declaration(_tool())
        self.assertIn("declares no effects", str(ctx.exception))

    def test_a_destructive_tool_is_checked_the_same_way(self):
        with self.assertRaises(EffectDeclarationError):
            check_declaration(_tool(ToolAuthority.DESTRUCTIVE))

    def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(EffectDeclarationError):
            check_declaration(_tool(effects=("magic",)))

    def test_a_file_effect_needs_its_paths(self):
        with self.assertRaises(EffectDeclarationError):
            check_declaration(_tool(effects=("file",)))
        check_declaration(_tool(effects=("file",), effect_path_args=("path",)))

    def test_a_file_effect_may_compute_its_paths(self):
        class Computed(ToolBase):
            authority = ToolAuthority.MUTATING
            effects = ("file",)

            @classmethod
            def effect_paths(cls, execution, arguments):
                return ["x"]
        check_declaration(Computed)

    def test_external_entity_shell_and_unknown_need_a_line(self):
        for kind in ("external", "entity", "shell", "unknown"):
            with self.assertRaises(EffectDeclarationError, msg=kind):
                check_declaration(_tool(effects=(kind,)))
            check_declaration(_tool(effects=(kind,), effect_line="Did a thing"))

    def test_none_needs_no_line(self):
        check_declaration(_tool(effects=("none",)))

    def test_both_registration_decorators_run_the_check(self):
        from core.tools.registry import custom_tool, default_tool

        class Args(BaseModel):
            pass
        with self.assertRaises(EffectDeclarationError):
            @default_tool(name="zz_bad_default", description="d", args_schema=Args, authority=ToolAuthority.MUTATING)
            class A(ToolBase):
                pass
        with self.assertRaises(EffectDeclarationError):
            @custom_tool(name="zz_bad_custom", description="d", args_schema=Args, authority=ToolAuthority.DESTRUCTIVE)
            class B(ToolBase):
                pass
        from core.tools.registry import CustomToolRegistry, DefaultToolRegistry
        self.assertNotIn("zz_bad_default", DefaultToolRegistry.all())
        self.assertNotIn("zz_bad_custom", CustomToolRegistry.all())

    def test_every_registered_default_tool_passes_and_the_state_changing_ones_declare_effects(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        tools = DefaultToolRegistry.all()
        self.assertGreater(len(tools), 30)
        for name, cls in tools.items():
            check_declaration(cls, name=name)
            if cls.authority != ToolAuthority.READ_ONLY:
                self.assertTrue(cls.effects, name)

    def test_every_entity_tool_has_a_handler_and_every_handler_a_tool(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        entity_tools = {n for n, c in DefaultToolRegistry.all().items() if "entity" in c.effects}
        self.assertEqual(entity_tools, set(undo.HANDLERS))
        self.assertEqual(entity_tools, {
            "create_daemon_config", "edit_daemon_config", "delete_daemon_config", "create_subagent_config",
            "edit_subagent_config", "delete_subagent_config", "schedule_wakeup", "background_process",
            "memory_store", "memory_forget", "rag_ingest", "script_save", "script_delete"})

    def test_git_and_posting_are_external_and_the_shell_is_scanned(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        tools = DefaultToolRegistry.all()
        for name in ("git_add", "git_commit", "git_checkout", "git_branch", "git_push", "http_post", "send_agent_message",
                     "trigger_daemon"):
            self.assertIn("external", tools[name].effects, name)
        self.assertIn("shell", tools["shell"].effects)
        self.assertIn("shell", tools["git_checkout"].effects)             # checkout rewrites files around the file tools
        self.assertEqual(tools["blackboard_write"].effects, ("none",))
        self.assertEqual(tools["project_artifact_write"].effects, ("file",))

    def test_an_mcp_tool_is_unknown(self):
        from core.tools.tool_adapter import build_toolbase_subclass_from_manifest
        manifest = SimpleNamespace(name="browser_click", description="d", input_schema={"type": "object", "properties": {}})
        cls = build_toolbase_subclass_from_manifest(manifest)
        self.assertEqual(cls.effects, ("unknown",))
        check_declaration(cls)

    def test_project_artifact_write_names_its_file(self):
        from tools.default.project_tools import ProjectArtifactWriteTool
        ex = SimpleNamespace(user_id="u", parent_project_id="p1", project_workspace=None)
        with patch("tools.default.project_tools.ProjectManager.get_artifact_path", return_value="/x/knowledge.eva"):
            self.assertEqual(ProjectArtifactWriteTool.effect_paths(ex, {"file": "knowledge"}), ["/x/knowledge.eva"])
        self.assertEqual(ProjectArtifactWriteTool.effect_paths(ex, {"file": "nonsense"}), [])
        self.assertEqual(ProjectArtifactWriteTool.effect_paths(SimpleNamespace(user_id="u", parent_project_id=None), {"file": "tasks"}), [])


# ---------------------------------------------------------------------------------------------------------
# effect records from the dispatcher (a fake tool of each kind)
# ---------------------------------------------------------------------------------------------------------

class _Args(BaseModel):
    url: str = "https://example.test/x"
    fail: bool = False


class _External(ToolBase):
    name, args_schema, authority = "post_it", _Args, ToolAuthority.MUTATING
    effects = ("external",)
    effect_line = "Sent an HTTP POST to {url}"

    async def run(self, args):
        return ToolResult(result={"error": "refused"} if args.get("fail") else {"ok": True})


class _Unknown(ToolBase):
    name, args_schema, authority = "mcp_thing", _Args, ToolAuthority.READ_ONLY
    effects = ("unknown",)
    effect_line = "Called the external tool"

    async def run(self, args):
        return ToolResult(result={"ok": True})


class _Quiet(ToolBase):
    name, args_schema, authority = "scratch", _Args, ToolAuthority.MUTATING
    effects = ("none",)

    async def run(self, args):
        return ToolResult(result={"ok": True})


class TestEffectRecords(RestoreEnv):
    async def call_fake(self, cls, **args):
        from core.tools.dispatcher import ToolDispatcher
        return await ToolDispatcher.execute_tool(call_id="c1", tool_name=cls.name, arguments=args,
                                                 tool_classes={cls.name: cls}, execution_metadata={"execution": self.execution()})

    async def test_an_external_action_is_recorded_as_not_undoable_with_a_neutral_line(self):
        _rid, seq = await self.turn()
        await self.call_fake(_External, url="https://example.test/a")
        rec = self.effects(seq)[0]
        self.assertEqual((rec["kind"], rec["undoable"], rec["tool"]), ("external", False, "post_it"))
        self.assertEqual(rec["line"], 'Sent an HTTP POST to "https://example.test/a"')

    async def test_a_failed_external_action_leaves_no_record(self):
        _rid, seq = await self.turn()
        await self.call_fake(_External, fail=True)
        self.assertEqual(self.effects(seq), [])

    async def test_an_unknown_effect_is_listed_even_for_a_read_only_tool(self):
        _rid, seq = await self.turn()
        await self.call_fake(_Unknown)
        self.assertEqual(self.effects(seq)[0]["kind"], "unknown")

    async def test_a_tool_with_no_lasting_effect_leaves_nothing(self):
        _rid, seq = await self.turn()
        await self.call_fake(_Quiet)
        self.assertEqual(self.effects(seq), [])

    async def test_a_cancelled_run_takes_its_effect_records_back_with_its_tool_round(self):
        rid, seq = await self.turn()
        call = await self.writer.model_call({"text": "x", "tool_calls": [{"id": "c1", "name": "post_it", "arguments": {}}]})
        await self.call_fake(_External)
        self.assertEqual(len(self.effects(seq)), 1)
        await view.truncate_from(self.ref, call, whole_turn=False)
        self.assertEqual(self.effects(seq), [])

    async def test_an_effect_record_between_a_call_and_its_result_does_not_hide_the_result(self):
        from core.record import history
        _rid, seq = await self.turn("do it")
        tc = SimpleNamespace(call_id="c1", tool_name="post_it", arguments={})
        await self.writer.model_call({"provider": "p", "model": "m", "text": "posting",
                                      "tool_calls": [{"id": "c1", "name": "post_it", "arguments": {}}]})
        await self.call_fake(_External)
        await self.writer.tool_results([tc], [(tc, {"ok": True, "result": {"ok": True}})])
        await self.writer.model_call({"provider": "p", "model": "m", "text": "done"})
        from tests.test_record_history_unit import _build
        h = await _build(self.writer)
        roles = [m["role"] for m in h.messages]
        self.assertIn("tool", roles)

    async def test_the_message_list_never_shows_effect_records(self):
        await self.turn()
        await self.call_fake(_External)
        rows = view.all_messages(self.ref, with_notices=True)
        self.assertEqual([r.role for r in rows], ["user"])


# ---------------------------------------------------------------------------------------------------------
# entities, with the real database
# ---------------------------------------------------------------------------------------------------------

class TestDaemonAndAgentUndo(RestoreEnv):
    async def daemon(self, name):
        from core.daemons.registry import daemon_registry
        return await daemon_registry.get(self.user, name)

    async def test_a_created_daemon_is_deleted_by_the_restore_and_comes_back_on_undo(self):
        _rid, seq = await self.turn()
        r = await self.call("create_daemon_config", {"name": "watcher", "trigger_message": "check", "run_interval_seconds": 120})
        self.assertTrue(r.output["created"] if isinstance(r.output, dict) else True)
        self.assertIsNotNone(await self.daemon("watcher"))
        pv = self.preview(seq)
        self.assertEqual(pv["entities"][0]["line"], 'Created the daemon "watcher"')
        out = await self.restore(seq)
        self.assertEqual(out["entities"][0]["status"], "undone")
        self.assertIsNone(await self.daemon("watcher"))
        await service.undo_restore(self.ref, out["restore_id"], user_id=self.user)
        back = await self.daemon("watcher")
        self.assertIsNotNone(back)
        self.assertEqual(back.trigger_message, "check")

    async def test_an_edited_daemon_gets_its_old_settings_back(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d1", "description": "old", "max_steps": 3})
        _rid, seq = await self.turn()
        await self.call("edit_daemon_config", {"name": "d1", "description": "new", "max_steps": 9})
        self.assertEqual((await self.daemon("d1")).description, "new")
        await self.restore(seq)
        row = await self.daemon("d1")
        self.assertEqual((row.description, row.max_steps), ("old", 3))

    async def test_a_deleted_daemon_is_brought_back(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d2", "description": "keep", "system_prompt": "be good"})
        _rid, seq = await self.turn()
        await self.call("delete_daemon_config", {"name": "d2"})
        self.assertIsNone(await self.daemon("d2"))
        await self.restore(seq)
        row = await self.daemon("d2")
        self.assertEqual((row.description, row.system_prompt), ("keep", "be good"))

    async def test_a_name_taken_again_is_left_alone(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d3", "description": "first"})
        _rid, seq = await self.turn()
        await self.call("delete_daemon_config", {"name": "d3"})
        await daemon_registry.upsert(self.user, {"name": "d3", "description": "someone made it again"})
        out = await self.restore(seq)
        self.assertEqual(out["entities"][0]["status"], "already_gone")
        self.assertEqual((await self.daemon("d3")).description, "someone made it again")

    async def test_a_daemon_someone_else_already_deleted_is_not_an_error(self):
        from core.daemons.registry import daemon_registry
        _rid, seq = await self.turn()
        await self.call("create_daemon_config", {"name": "d4", "trigger_message": "x"})
        await daemon_registry.delete(self.user, "d4")
        out = await self.restore(seq)
        self.assertEqual(out["entities"][0]["status"], "already_gone")

    async def test_a_refused_create_leaves_no_effect(self):
        from core.daemons.registry import daemon_registry
        await daemon_registry.upsert(self.user, {"name": "d5"})
        _rid, seq = await self.turn()
        await self.call("create_daemon_config", {"name": "d5"})                    # already exists: the tool refuses
        self.assertEqual(self.effects(seq), [])

    async def test_agent_definitions_are_undone_the_same_way(self):
        from core.agents.registry import SubagentRegistry
        reg = SubagentRegistry()
        _rid, seq = await self.turn()
        await self.call("create_subagent_config", {"name": "helper", "description": "helps", "system_prompt": "help"})
        self.assertIsNotNone(await reg.get(self.user, "helper"))
        await self.restore(seq)
        self.assertIsNone(await reg.get(self.user, "helper"))

    async def test_entities_are_undone_newest_first(self):
        _rid, seq = await self.turn()
        await self.call("create_daemon_config", {"name": "o1", "trigger_message": "a"})
        await self.call("edit_daemon_config", {"name": "o1", "description": "later"})
        out = await self.restore(seq)
        self.assertEqual([e["tool"] for e in out["entities"]], ["edit_daemon_config", "create_daemon_config"])
        self.assertIsNone(await self.daemon("o1"))

    async def test_entities_off_leaves_them_alone(self):
        _rid, seq = await self.turn()
        await self.call("create_daemon_config", {"name": "o2", "trigger_message": "a"})
        out = await self.restore(seq, entities=False)
        self.assertEqual(out["entities"], [])
        self.assertIsNotNone(await self.daemon("o2"))

    async def test_a_handler_that_raises_is_a_status_not_a_crash(self):
        _rid, seq = await self.turn()
        await self.call("create_daemon_config", {"name": "o3", "trigger_message": "a"})
        with patch("core.daemons.registry.daemon_registry.delete", new=AsyncMock(side_effect=RuntimeError("db down"))):
            out = await self.restore(seq)
        self.assertEqual(out["entities"][0]["status"], "failed")


class TestMemoryUndo(RestoreEnv):
    async def facts(self):
        from core.db.repository import MemoryRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return await MemoryRepo.get_user_facts(db, self.user)

    async def test_a_stored_fact_is_deleted_and_comes_back_on_undo(self):
        _rid, seq = await self.turn()
        await self.call("memory_store", {"scope": "user", "content": "likes tea"})
        self.assertEqual([f.fact for f in await self.facts()], ["likes tea"])
        out = await self.restore(seq)
        self.assertEqual(await self.facts(), [])
        await service.undo_restore(self.ref, out["restore_id"], user_id=self.user)
        self.assertEqual([f.fact for f in await self.facts()], ["likes tea"])

    async def test_a_forgotten_fact_is_put_back(self):
        from core.db.repository import MemoryRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            row = await MemoryRepo.add_user_fact(db, self.user, "lives in Oslo", category="home")
        _rid, seq = await self.turn()
        await self.call("memory_forget", {"entry_id": row.id, "scope": "user"})
        self.assertEqual(await self.facts(), [])
        await self.restore(seq)
        back = await self.facts()
        self.assertEqual([(f.fact, f.category) for f in back], [("lives in Oslo", "home")])

    async def test_an_agent_entry_is_undone(self):
        from core.db.repository import MemoryRepo
        from core.db.session import AsyncSessionLocal
        _rid, seq = await self.turn()
        await self.call("memory_store", {"scope": "agent", "content": "api quirk", "scope_key": "assistant"})
        await self.restore(seq)
        async with AsyncSessionLocal() as db:
            self.assertEqual(await MemoryRepo.get_agent_entry(db, "none", self.user), None)
        from sqlalchemy import select
        from core.db.models import AgentMemoryEntry
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(AgentMemoryEntry).where(AgentMemoryEntry.user_id == self.user))).scalars().all()
        self.assertEqual(rows, [])

    async def test_a_disabled_memory_store_changes_nothing_and_records_nothing(self):
        from config.settings import set_user_session
        set_user_session(self.user, provider="p", model="m", tool_approval_mode="auto", user_memory_enabled=False)
        _rid, seq = await self.turn()
        await self.call("memory_store", {"scope": "user", "content": "x"})
        self.assertEqual(self.effects(seq), [])


class TestOtherHandlers(RestoreEnv):
    async def test_a_wakeup_is_cancelled_while_pending_and_left_when_it_already_fired(self):
        handler = undo.handler_for("schedule_wakeup")
        ctx = undo.Ctx(self.user, self.conv)
        row = SimpleNamespace(status="pending")
        repo = MagicMock()
        repo.get = AsyncMock(return_value=row)
        repo.mark_cancelled = AsyncMock()
        canon = {"tool": "schedule_wakeup", "undoable": True, "entity": {"type": "wakeup", "id": "w1"}}
        with patch("core.db.repository.WakeupRepo", repo):
            self.assertEqual((await handler.undo(ctx, canon))["status"], "undone")
            repo.mark_cancelled.assert_awaited_once()
            row.status = "resolved"
            self.assertEqual((await handler.undo(ctx, canon))["status"], "already_gone")
            repo.get = AsyncMock(return_value=None)
            self.assertEqual((await handler.undo(ctx, canon))["status"], "already_gone")

    async def test_a_wakeup_effect_is_recorded_from_the_result(self):
        handler = undo.handler_for("schedule_wakeup")
        result = ToolResult(result={"ok": True, "wakeup_id": "w9", "wake_at": "2026-01-01T00:00:00"})
        self.assertTrue(handler.applied({}, result))
        self.assertFalse(handler.applied({}, ToolResult(result={"error": "already pending"})))
        self.assertEqual(handler.describe(None, {}, result, None)["entity"]["id"], "w9")

    async def test_a_started_background_process_is_stopped_and_a_stop_is_only_listed(self):
        handler = undo.handler_for("background_process")
        started = ToolResult(result={"process_id": "p1", "pid": 12})
        self.assertTrue(handler.applied({"action": "start"}, started))
        self.assertFalse(handler.applied({"action": "start"}, ToolResult(result={"process_id": "p1", "already_running": True})))
        self.assertFalse(handler.applied({"action": "tail"}, started))
        self.assertTrue(handler.describe(None, {"action": "start"}, started, None)["undoable"])
        self.assertFalse(handler.describe(None, {"action": "stop", "process_id": "p1"}, started, None)["undoable"])
        canon = {"tool": "background_process", "undoable": True, "entity": {"type": "process", "id": "p1"}}
        ctx = undo.Ctx(self.user)
        with patch("core.shell.executor.ShellExecutor.stop_background", new=AsyncMock(return_value={"status": "stopped"})) as stop:
            self.assertEqual((await handler.undo(ctx, canon))["status"], "undone")
            stop.assert_awaited_once_with("p1", self.user)
        with patch("core.shell.executor.ShellExecutor.stop_background", new=AsyncMock(return_value={"error": "not running"})):
            self.assertEqual((await handler.undo(ctx, canon))["status"], "already_gone")
        with patch("core.shell.executor.ShellExecutor.stop_background", new=AsyncMock(side_effect=RuntimeError("x"))):
            self.assertEqual((await handler.undo(ctx, canon))["status"], "failed")

    async def test_rag_undo_removes_only_the_chunks_this_call_added(self):
        handler = undo.handler_for("rag_ingest")
        canon = {"tool": "rag_ingest", "undoable": True,
                 "entity": {"type": "rag_document", "filename": "n.txt", "before_ids": ["old1"]}}
        collection = MagicMock()
        client = MagicMock()
        client.get_or_create_collection.return_value = collection
        with patch("core.restore.undo._rag_ids", return_value=["old1", "new1", "new2"]), \
                patch("core.rag.client.get_chroma_client", return_value=client):
            outcome = await handler.undo(undo.Ctx(self.user), canon)
        self.assertEqual(outcome["status"], "undone")
        collection.delete.assert_called_once_with(ids=["new1", "new2"])

    async def test_rag_undo_with_nothing_left_is_already_gone(self):
        handler = undo.handler_for("rag_ingest")
        canon = {"tool": "rag_ingest", "undoable": True, "entity": {"filename": "n.txt", "before_ids": ["a"]}}
        with patch("core.restore.undo._rag_ids", return_value=["a"]):
            self.assertEqual((await handler.undo(undo.Ctx(self.user), canon))["status"], "already_gone")

    async def test_rag_capture_and_filename_rules(self):
        ex = SimpleNamespace(user_id=self.user, conversation_id=self.conv, project_workspace=self.root)
        self.assertEqual(undo._rag_filename(ex, {"content": "t", "label": "notes"}), "notes.txt")
        self.assertEqual(undo._rag_filename(ex, {"content": "t"}), "content.txt")
        self.assertEqual(undo._rag_filename(ex, {"path": "docs/a.md"}), "a.md")
        handler = undo.handler_for("rag_ingest")
        with patch("core.restore.undo._rag_ids", return_value=["i1"]):
            before = await handler.capture(ex, {"content": "t"})
        self.assertEqual(before, {"filename": "content.txt", "before_ids": ["i1"]})
        with patch("core.restore.undo._rag_ids", side_effect=RuntimeError("chroma down")):
            self.assertIsNone(await handler.capture(ex, {"content": "t"}))

    async def test_an_unsupported_or_not_undoable_effect_says_so(self):
        out = await undo.undo_effect(undo.Ctx(self.user), {"tool": "background_process", "undoable": False})
        self.assertEqual(out["status"], "unsupported")
        out = await undo.undo_effect(undo.Ctx(self.user), {"tool": "no_such_tool", "undoable": True})
        self.assertEqual(out["status"], "unsupported")
        self.assertEqual((await undo.redo_effect(undo.Ctx(self.user), "no_such_tool", {}))["status"], "unsupported")


# ---------------------------------------------------------------------------------------------------------
# the preview contract and the ledger
# ---------------------------------------------------------------------------------------------------------

class TestPreviewAndLedger(RestoreEnv):
    async def test_the_preview_lists_what_cannot_be_undone_apart_from_what_can(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        from core.tools.dispatcher import ToolDispatcher
        await ToolDispatcher.execute_tool(call_id="x", tool_name="post_it", arguments={"url": "https://e.test/"},
                                          tool_classes={"post_it": _External}, execution_metadata={"execution": self.execution()})
        pv = self.preview(seq)
        self.assertEqual(len(pv["files"]), 1)
        self.assertEqual(pv["cannot_undo"], ['Sent an HTTP POST to "https://e.test/"'])
        self.assertTrue(pv["has_changes"])

    async def test_a_conversation_with_no_changes_previews_as_the_plain_rewind(self):
        _rid, seq = await self.turn()
        pv = self.preview(seq)
        self.assertFalse(pv["has_changes"])
        self.assertEqual((pv["files"], pv["entities"], pv["cannot_undo"]), ([], [], []))

    async def test_turn_start_of_snaps_any_message_of_a_turn_to_its_user_message(self):
        rid, seq = await self.turn("first")
        call = await self.writer.model_call({"text": "t", "tool_calls": [{"id": "c", "name": "x", "arguments": {}}]})
        rid2, seq2 = await self.turn("second")
        self.assertEqual(service.turn_start_of(self.ref, call)["id"], rid)
        self.assertEqual(service.turn_start_of(self.ref, rid2)["seq"], seq2)
        self.assertIsNone(service.turn_start_of(self.ref, "no-such-id"))

    async def test_what_cannot_be_undone_is_carried_and_shown_to_the_model_neutrally(self):
        rid, seq = await self.turn()
        from core.tools.dispatcher import ToolDispatcher
        await ToolDispatcher.execute_tool(call_id="x", tool_name="post_it", arguments={"url": "https://e.test/a"},
                                          tool_classes={"post_it": _External}, execution_metadata={"execution": self.execution()})
        self.write("a.txt", "one")
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        carried = ledger.collect_carryover(self.ref, seq)
        self.assertEqual([c["kind"] for c in carried], ["external"])                  # the undoable file change is not carried
        await view.truncate_from(self.ref, rid)
        self.assertEqual(ledger.ledger_section(self.ref), "")                           # nothing live until written
        await ledger.write_carried(self.writer, carried)
        section = ledger.ledger_section(self.ref)
        self.assertIn('- Sent an HTTP POST to "https://e.test/a"', section)
        self.assertTrue(section.startswith("Already done outside this conversation"))
        for word in ("rewind", "rewound", "revert", "undo "):
            self.assertNotIn(word, section.lower().replace("not undone", ""))

    async def test_changes_kept_on_purpose_are_carried_too_and_marked(self):
        rid, seq = await self.turn()
        self.write("a.txt", "one")
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        carried = ledger.collect_carryover(self.ref, seq, keep_changes=True)
        self.assertEqual(carried[0]["kind"], "file")
        self.assertTrue(carried[0]["still_in_place"])
        await view.truncate_from(self.ref, rid)
        await ledger.write_carried(self.writer, carried)
        self.assertIn("(changes still in place)", ledger.ledger_section(self.ref))

    async def test_a_protected_file_is_carried_without_its_name_or_content(self):
        rid, seq = await self.turn()
        self.write(".env", "S=1")
        await self.call("write_file", {"path": ".env", "content": "S=SECRETVALUE"})
        carried = ledger.collect_carryover(self.ref, seq)
        self.assertEqual(carried[0]["line"], "Changed a protected file (not restored)")
        await view.truncate_from(self.ref, rid)
        await ledger.write_carried(self.writer, carried)
        self.assertNotIn("SECRETVALUE", ledger.ledger_section(self.ref))

    async def test_the_section_is_capped_newest_first_with_a_count_of_the_rest(self):
        for i in range(35):
            await self.writer.event("effect", {"event": "carried", "kind": "external", "tool": "t", "line": f"Action {i}",
                                               "undoable": False, "when": f"2026-11-27T10:{i:02d}:00"})
        lines, more = ledger.ledger_lines(self.ref)
        self.assertEqual((len(lines), more), (30, 5))
        self.assertTrue(lines[0].startswith("Action 34"))
        section = ledger.ledger_section(self.ref)
        self.assertIn("- and 5 earlier actions", section)

    async def test_the_same_action_is_listed_once(self):
        for _ in range(3):
            await self.writer.event("effect", {"event": "carried", "kind": "external", "tool": "t", "line": "Did it",
                                               "undoable": False, "when": "2026-11-27T10:00:00"})
        self.assertEqual(len(ledger.ledger_lines(self.ref)[0]), 1)

    async def test_no_carried_effects_means_no_section(self):
        await self.turn()
        self.assertEqual(ledger.ledger_section(self.ref), "")

    async def test_carrying_twice_keeps_the_original_identity(self):
        rid, seq = await self.turn()
        from core.tools.dispatcher import ToolDispatcher
        await ToolDispatcher.execute_tool(call_id="x", tool_name="post_it", arguments={"url": "https://e.test/a"},
                                          tool_classes={"post_it": _External}, execution_metadata={"execution": self.execution()})
        first = ledger.collect_carryover(self.ref, seq)
        await view.truncate_from(self.ref, rid)
        await ledger.write_carried(self.writer, first)
        rid2, seq2 = await self.turn("again")
        second = ledger.collect_carryover(self.ref, 0)
        self.assertEqual(second[0]["carried_from"], first[0]["carried_from"])

    async def test_the_system_prompt_gets_the_section_before_the_environment_block(self):
        import inspect
        from core.execution import worker
        src = inspect.getsource(worker.ExecutionWorker._assemble_system_prompt) if hasattr(worker, "ExecutionWorker") else ""
        if not src:
            src = open(worker.__file__, encoding="utf-8").read()
        self.assertLess(src.index("ledger_section"), src.index("Inject Environment Context block"))
