"""
What a stopped run leaves behind, and restore points without a turn to rewind to (2026-12-03).

Found by the frontend's live pass and while checking it:

  1. a stop cut the plan and the checklist with the run's messages, so a reload showed a question with nothing under it
  2. it also cut the record of what the run had already done: the model was not told a command had run and could run it again,
     and the rewind dialog no longer listed it
  3. a daemon's run saved restore points that nothing could ever use, shown as "Untitled chat" and not removable
"""
from __future__ import annotations

import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.record import context as record_context
from core.record import history, view
from core.record.backend import StreamRef, get_backend
from core.record.recorder import RecordWriter
from core.record.stopped import cut_stopped_run
from core.restore import effects, ledger, rewind, service
from core.restore.hook import store_for
from core.types import StepProgressChunk, TextChunk
from tests.restore_support import RestoreEnv
from tests.test_record_history_unit import _build


def _uid(prefix="st"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _echo(line):
    return ["cmd", "/c", line] if os.name == "nt" else ["sh", "-c", line]


class Stopped(RestoreEnv):
    """A turn that did things, ready to be stopped."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ex = f"ex-{uuid.uuid4().hex[:6]}"
        self.writer = RecordWriter.for_conversation(self.user, self.conv, execution_id=self.ex)
        token = record_context.set_current(self.writer)
        self.addCleanup(record_context.reset, token)

    async def tool_round(self):
        """The model asks for tools: the record a stop cuts from."""
        return await self.writer.model_call({"text": "secret narration", "tool_calls": [{"id": "c1", "name": "shell", "arguments": {}}]})

    async def shell(self, line="echo sent> sent.txt"):
        await self.call("shell", {"cmd": _echo(line), "cwd": self.root, "timeout": 30},
                        execution=self.execution(execution_id=self.ex))

    async def tasks(self, agent="orchestrator", status="not_finished", **extra):
        await self.writer.event("tasks", {"execution_id": self.ex, "agent": agent, "final": True, "source": "tool",
                                          "tasks": [{"title": f"{agent} item", "status": status}], **extra})

    async def plan(self, statuses=("completed", "running", "pending"), status="executing", **extra):
        await self.writer.event("plan", {"execution_id": self.ex, "event": "final", "status": status, "goal": "the goal",
                                         "steps": [{"index": i, "title": f"step {i}", "status": s} for i, s in enumerate(statuses)],
                                         **extra})

    async def stop(self, first):
        return await cut_stopped_run(self.user, self.conv, None, self.ex, first)

    def rows(self):
        return view.all_messages(self.ref, with_notices=True)             # what the message list of a reload shows

    def types(self):
        return [r.type for r in self.rows()]

    def kinds(self):
        return [e["kind"] for e in self.effects() if e.get("event") != "carried"]

    def notes(self):
        return ledger.ledger_lines(self.ref)[0]


# ---------------------------------------------------------------------------------------------------------------------
# 1. what was done stays known
# ---------------------------------------------------------------------------------------------------------------------

class TestWhatWasDone(Stopped):

    async def test_the_run_is_cut_and_its_actions_are_not_lost(self):
        _rid, seq = await self.turn("do it")
        first = await self.tool_round()
        await self.shell()
        removed = await self.stop(first)
        self.assertGreaterEqual(removed, 1)
        self.assertNotIn("tool_call", self.types())
        self.assertEqual(self.kinds(), ["shell"])                                  # the action's own record
        pv = self.preview(seq)
        self.assertEqual(len(pv["shell_commands"]), 1)                             # listed once, not again as a note
        self.assertEqual([f["action"] for f in pv["files"]], ["delete"])
        [note] = self.notes()
        self.assertIn("shell", note.lower())
        self.assertIn("that was then stopped", note)                           # not "outside this conversation" alone
        self.assertIn("Already done outside this conversation", ledger.ledger_section(self.ref))

    async def test_a_file_change_is_noted_as_still_in_place(self):
        await self.turn()
        first = await self.tool_round()
        await self.call("write_file", {"path": "a.txt", "content": "new"}, execution=self.execution(execution_id=self.ex))
        await self.stop(first)
        [note] = self.notes()
        self.assertIn("a.txt", note)
        self.assertIn("still in place", note)

    async def test_the_model_reads_neither_the_run_nor_its_checklist_and_plan(self):
        await self.turn("do it")
        first = await self.tool_round()
        await self.tasks()
        await self.plan()
        await self.stop(first)
        sent = repr(await _build(self.writer))
        for hidden in ("secret narration", "orchestrator item", "the goal", "step 0"):
            self.assertNotIn(hidden, sent)
        self.assertIn("do it", sent)

    async def test_an_entity_change_can_still_be_undone_by_a_rewind(self):
        _rid, seq = await self.turn()
        first = await self.tool_round()
        await effects.record_effect(self.execution(execution_id=self.ex), {"event": "done", "kind": "entity", "undoable": True,
                                                                           "tool": "daemon_create", "line": "Created a daemon"})
        await self.stop(first)
        self.assertEqual([e["line"] for e in self.preview(seq)["entities"]], ["Created a daemon"])

    async def test_a_background_subagents_action_is_kept_too(self):
        await self.turn()
        first = await self.tool_round()
        await effects.record_effect(self.execution(execution_id="another-run"), {"event": "done", "kind": "external", "undoable": False,
                                                                                  "tool": "http_request", "line": "Sent a POST"})
        await self.stop(first)
        self.assertEqual(self.kinds(), ["external"])
        self.assertTrue(self.notes()[0].startswith("Sent a POST"))

    async def test_a_kept_action_keeps_the_time_it_happened(self):
        await self.turn()
        first = await self.tool_round()
        await effects.record_effect(self.execution(execution_id=self.ex), {"event": "done", "kind": "external", "line": "Sent a POST"})
        happened = effects.live_effects(self.ref)[0]["ts"]
        await self.stop(first)
        kept, note = [e["canon"] for e in effects.live_effects(self.ref)]
        self.assertEqual((kept["when"], note["when"]), (happened, happened))        # so a later rewind cannot note it twice

    async def test_actions_before_the_cut_are_not_written_twice(self):
        await self.turn()
        await effects.record_effect(self.execution(execution_id=self.ex), {"event": "done", "kind": "external", "line": "Earlier"})
        first = await self.tool_round()
        await self.stop(first)
        self.assertEqual(self.kinds(), ["external"])
        self.assertEqual(self.notes(), [])

    async def rewound(self, mode):
        rid, _seq = await self.turn("do it")
        first = await self.tool_round()
        await self.call("write_file", {"path": "a.txt", "content": "new"}, execution=self.execution(execution_id=self.ex))
        await effects.record_effect(self.execution(execution_id=self.ex), {"event": "done", "kind": "external", "line": "Sent a POST"})
        await self.stop(first)
        self.assertEqual(len(self.notes()), 2)
        await rewind.rewind(self.ref, user_id=self.user, to_message_id=rid, mode=mode)
        return self.notes()

    async def test_after_a_rewind_that_put_the_files_back_the_file_note_is_gone(self):
        notes = await self.rewound(rewind.MODE_BOTH)
        self.assertFalse(os.path.exists(self.p("a.txt")))
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("Sent a POST"))

    async def test_after_a_conversation_only_rewind_each_thing_is_noted_once(self):
        notes = await self.rewound(rewind.MODE_CONVERSATION)
        self.assertEqual(len(notes), 2, notes)

    async def test_a_cut_that_cannot_work_out_what_to_keep_still_cuts(self):
        await self.turn()
        first = await self.tool_round()
        with patch("core.record.stopped._to_keep", side_effect=OSError("disk")):
            await self.stop(first)
        self.assertNotIn("tool_call", self.types())

    async def test_an_unknown_first_record_changes_nothing(self):
        await self.turn()
        await self.tool_round()
        self.assertEqual(await self.stop("nothing-like-this"), 0)
        self.assertIn("tool_call", self.types())


# ---------------------------------------------------------------------------------------------------------------------
# 2. what a reload shows
# ---------------------------------------------------------------------------------------------------------------------

class TestWhatTheScreenShows(Stopped):

    async def test_the_checklist_and_the_plan_come_back_after_the_cut(self):
        await self.turn()
        first = await self.tool_round()
        await self.tasks(status="done")
        await self.plan()
        await self.stop(first)
        self.assertEqual(self.types()[1:], ["tasks", "plan"])
        plan = [r for r in self.rows() if r.type == "plan"][0]
        self.assertEqual(plan.detail["status"], "cancelled")
        self.assertEqual([s["status"] for s in plan.detail["steps"]], ["completed", "cancelled", "pending"])
        self.assertIn("Plan cancelled", plan.content)

    async def test_a_failed_plan_stays_failed(self):
        await self.turn()
        first = await self.tool_round()
        await self.plan(status="failed", statuses=("failed",))
        await self.stop(first)
        self.assertEqual([r for r in self.rows() if r.type == "plan"][0].detail["status"], "failed")

    async def test_a_stopped_plan_is_not_summarised_as_carried_out(self):
        await self.turn()
        first = await self.tool_round()
        await self.plan()
        await self.stop(first)
        records = list(view.live_records(self.ref, resolve=True))
        self.assertTrue([r for r in records if r.get("kind") == "plan"])
        self.assertNotIn("PLAN CARRIED OUT", history.render_for_summary(records))

    async def test_only_the_runs_own_lists_and_only_their_last_state(self):
        await self.turn()
        first = await self.tool_round()
        await self.tasks(status="pending")
        await self.tasks(status="done")
        await self.tasks(agent="helper", parent_call_id="c1")                       # its tool call is cut
        await self.writer.event("tasks", {"execution_id": "other-run", "agent": "orchestrator", "tasks": [{"title": "not mine"}]})
        await self.stop(first)
        lists = [r.detail["tasks"] for r in self.rows() if r.type == "tasks"]
        self.assertEqual(lists, [[{"title": "orchestrator item", "status": "done"}]])

    async def test_a_stop_at_the_step_limit_question_is_still_shown(self):
        await self.turn()
        first = await self.tool_round()
        for cancelled, execution_id in ((False, self.ex), (True, "another-run"), (True, self.ex)):
            await self.writer.event("gate", {"gate": "step_extension", "event": "resolved", "continue": False, "timed_out": False,
                                             "cancelled": cancelled, "execution_id": execution_id})
        await self.stop(first)
        self.assertEqual([r.content for r in self.rows() if r.type == "approval"], ["Stopped while asking about the step limit"])

    async def test_a_stop_at_a_question_the_model_asked_is_still_shown(self):
        # UX-03: the question the run was waiting on when it was stopped; the turn's own messages are cut, this row stays
        await self.turn()
        first = await self.tool_round()
        questions = [{"question": "Which database?", "header": "Database", "options": [{"label": "A", "description": ""}, {"label": "B", "description": ""}],
                      "multi_select": False}]
        for cancelled, execution_id in ((False, self.ex), (True, "another-run"), (True, self.ex)):
            await self.writer.event("gate", {"gate": "question", "event": "resolved", "outcome": "cancelled" if cancelled else "answered",
                                             "cancelled": cancelled, "questions": questions, "answers": {}, "execution_id": execution_id})
        await self.stop(first)
        self.assertEqual([r.content for r in self.rows() if r.type == "question"], ["Stopped while asking a question"])

    async def test_a_question_still_open_when_the_run_is_cut_is_shown_as_stopped(self):
        # the run is cut as soon as it ends, which can be before the question's own wait wrote its "resolved"
        await self.turn()
        first = await self.tool_round()
        questions = [{"question": "Which database?", "header": "Database", "options": [{"label": "A", "description": ""}, {"label": "B", "description": ""}],
                      "multi_select": False}]
        await self.writer.event("gate", {"gate": "question", "event": "requested", "call_id": "q1", "questions": questions, "execution_id": self.ex})
        await self.stop(first)
        rows = [r for r in self.rows() if r.type == "question"]
        self.assertEqual([r.content for r in rows], ["Stopped while asking a question"])
        self.assertEqual((rows[0].detail["outcome"], rows[0].detail["call_id"], len(rows[0].detail["questions"])), ("cancelled", "q1", 1))

    async def test_a_question_that_was_answered_is_not_shown_again_after_a_stop_and_one_that_was_stopped_is_shown_once(self):
        await self.turn()
        first = await self.tool_round()
        questions = [{"question": "Which?", "header": "Pick", "options": [{"label": "A", "description": ""}, {"label": "B", "description": ""}],
                      "multi_select": False}]
        for call_id, resolved in (("answered-one", {"outcome": "answered", "cancelled": False}), ("stopped-one", {"outcome": "cancelled", "cancelled": True})):
            await self.writer.event("gate", {"gate": "question", "event": "requested", "call_id": call_id, "questions": questions, "execution_id": self.ex})
            await self.writer.event("gate", {"gate": "question", "event": "resolved", "call_id": call_id, "questions": questions, "answers": {},
                                             "execution_id": self.ex, **resolved})
        await self.writer.event("gate", {"gate": "question", "event": "requested", "call_id": "another-runs", "questions": questions, "execution_id": "another-run"})
        await self.stop(first)
        rows = [r for r in self.rows() if r.type == "question"]
        self.assertEqual([r.detail["call_id"] for r in rows], ["stopped-one"])             # not the answered one, not another run's

    async def test_a_refused_call_is_still_shown_and_in_order(self):
        await self.turn()
        first = await self.tool_round()
        await self.tasks()
        await self.writer.event("gate", {"gate": "tool_approval", "event": "resolved", "call_id": "c1", "tool_name": "shell",
                                         "approved": False, "execution_id": self.ex})
        await self.writer.event("gate", {"gate": "tool_approval", "event": "resolved", "call_id": "c0", "tool_name": "shell",
                                         "approved": True, "execution_id": self.ex})
        await self.stop(first)
        self.assertEqual(self.types()[1:], ["tasks", "approval"])


# ---------------------------------------------------------------------------------------------------------------------
# 3. real runs, stopped
# ---------------------------------------------------------------------------------------------------------------------

class RealRun(Stopped):

    def execution_record(self):
        from core.execution.models import ConversationExecution, ExecutionStatus
        return ConversationExecution(execution_id=self.ex, conversation_id=self.conv, user_id=self.user, session_id="s",
                                     status=ExecutionStatus.PENDING, buffer=None)

    async def run_it(self, module, entry, execution):
        from core.broker import local_broker as broker
        from core.broker.shadow_buffer import LocalShadowBuffer
        reg = module.redis_execution_registry
        patches = [patch.object(reg, name, new=AsyncMock()) for name in
                   ("mark_execution_running", "update_execution", "heartbeat", "connect", "mark_execution_finished",
                    "mark_execution_cancelled", "mark_execution_planning") if hasattr(reg, name)]
        patches += [patch.object(broker, "get_shadow_buffer", return_value=LocalShadowBuffer()),
                    patch.object(module.ExecutionStateMachine, "assert_transition_allowed"),
                    patch.object(module.event_bus, "publish")]
        if hasattr(module, "ExecutionBlackboard"):
            blackboard = MagicMock()
            blackboard.delete = AsyncMock()
            patches.append(patch.object(module, "ExecutionBlackboard", return_value=blackboard))
        for p in patches:
            p.start()
        try:
            await entry()
        finally:
            for p in reversed(patches):
                p.stop()

    async def finalize(self, execution):
        from core.execution import worker_finalize as wf
        with patch.object(wf.title_generator, "generate_and_save", new=AsyncMock()), \
             patch.object(wf.memory_extractor, "extract_and_store", new=AsyncMock()), \
             patch.object(wf, "_flush_metrics", new=AsyncMock()), patch.object(wf, "HookRunner", new=MagicMock()):
            await wf._finalize_execution(
                execution_id=self.ex, execution=execution, conversation_id=self.conv, user_id=self.user,
                execution_mode="conversational", session={}, resolved_project_id=None, project_status=None,
                captured_context={}, first_tool_step_msg_id=[self.writer.first_tool_round_id])


class TestARealRunStopped(RealRun):

    async def test_a_stopped_conversational_run(self):
        import core.execution.runner as mod
        from core.progress.tasks import set_list
        await self.turn("do it")
        execution = self.execution_record()
        test = self

        class Agent:
            async def call(self, messages, stream=True):
                await test.tool_round()
                yield TextChunk(content="working")
                await set_list(execution, [{"title": "a", "status": "done"}, {"title": "b", "status": "in_progress"}])
                await test.shell()
                execution.cancel_token.cancelled = True
                yield TextChunk(content="more")

        await self.run_it(mod, lambda: mod.run_execution(execution=execution, agent=Agent(),
                                                         messages=[{"role": "user", "content": "do it"}], finalizer=AsyncMock()), execution)
        self.assertEqual(execution.status.value, "cancelled")
        await self.finalize(execution)
        self.assertNotIn("tool_call", self.types())
        [row] = [r for r in self.rows() if r.type == "tasks"]
        self.assertEqual([t["status"] for t in row.detail["tasks"]], ["done", "not_finished"])
        self.assertEqual(self.kinds(), ["shell"])
        self.assertEqual(len(self.notes()), 1)

    async def test_a_stopped_plan(self):
        import core.execution.pev_runner as mod
        await self.turn("do the plan")
        execution = self.execution_record()
        plan = {"goal": "the goal", "success_criteria": [], "steps": [
            {"index": i, "title": f"step {i}", "description": "d", "tool_hint": None, "status": "pending", "result_summary": None,
             "verified": False, "verification_notes": None} for i in range(2)]}

        class Agent:
            async def call(self, messages, stream=True):
                yield TextChunk(content="partial")
                execution.cancel_token.cancelled = True
                yield TextChunk(content="never")

        held = []                       # the stream is kept alive, so only an explicit close can write its closing records in time
        real_stream = mod._pev_stream

        def keeping(**kw):
            stream = real_stream(**kw)
            held.append(stream)
            return stream

        async def go():
            with patch.object(mod.planner_engine, "generate", new=AsyncMock(return_value=plan)), \
                    patch.object(mod, "_pev_stream", keeping):
                await mod.run_pev_execution(execution=execution, agent=Agent(), messages=[{"role": "user", "content": "x"}],
                                            finalizer=AsyncMock())

        await self.run_it(mod, go, execution)
        self.assertEqual(execution.status.value, "cancelled")
        await self.finalize(execution)
        [row] = [r for r in self.rows() if r.type == "plan"]
        self.assertEqual(row.detail["status"], "cancelled")
        self.assertEqual([s["title"] for s in row.detail["steps"]], ["step 0", "step 1"])
        self.assertNotIn("running", [s["status"] for s in row.detail["steps"]])
        [tasks] = [r for r in self.rows() if r.type == "tasks"]
        self.assertNotIn("in_progress", [t["status"] for t in tasks.detail["tasks"]])
        self.assertNotIn("the goal", repr(await _build(self.writer)))

    async def test_a_run_that_ended_after_a_refusal_keeps_the_same_things(self):
        from core.execution.models import ExecutionStatus
        await self.turn()
        await self.tool_round()
        await self.tasks()
        execution = self.execution_record()
        execution.status = ExecutionStatus.ABORTED
        await self.finalize(execution)
        self.assertEqual(self.types()[1:], ["tasks"])

    async def test_a_run_that_finished_is_not_cut(self):
        from core.execution.models import ExecutionStatus
        await self.turn()
        await self.tool_round()
        execution = self.execution_record()
        execution.status = ExecutionStatus.COMPLETED
        with patch("asyncio.create_task", side_effect=lambda coro, **kw: coro.close()):
            await self.finalize(execution)
        self.assertIn("tool_call", self.types())


# ---------------------------------------------------------------------------------------------------------------------
# 4. no turn to rewind to: no restore point
# ---------------------------------------------------------------------------------------------------------------------

class TestNoRestorePointWithoutATurn(RestoreEnv):

    def daemon_run(self):
        did = str(uuid.uuid4())
        writer = RecordWriter.for_daemon_run(self.user, did, "run-1")
        token = record_context.set_current(writer)
        self.addCleanup(record_context.reset, token)
        return did, self.execution(conversation_id=did, execution_mode="daemon")

    def saved(self, conversation_id):
        store = store_for(StreamRef.conversation(self.user, conversation_id))
        return store.manifest() if store.exists() else []

    async def test_a_daemons_run_saves_none_and_its_tools_still_work(self):
        did, execution = self.daemon_run()
        self.write("old.txt", "before")
        await self.call("write_file", {"path": "old.txt", "content": "after"}, execution=execution)
        await self.call("shell", {"cmd": _echo("echo x> made.txt"), "cwd": self.root, "timeout": 30}, execution=execution)
        self.assertEqual(self.read("old.txt"), "after")
        self.assertTrue(os.path.exists(self.p("made.txt")))
        self.assertEqual(self.saved(did), [])
        self.assertFalse((get_backend().folder(StreamRef.conversation(self.user, did)) / "restore").exists())

    async def test_strict_restore_does_not_refuse_a_daemon(self):
        _did, execution = self.daemon_run()
        with patch("config.settings.RESTORE_STRICT", True):
            await self.call("write_file", {"path": "a.txt", "content": "x"}, execution=execution)
        self.assertEqual(self.read("a.txt"), "x")

    async def test_the_project_updater_saves_none_for_a_daemon_either(self):
        from core.restore import direct
        did, _execution = self.daemon_run()
        await RecordWriter.for_conversation(self.user, did).event("note", {"text": "a folder an older daemon run left"})
        token = await direct.begin_write(self.user, did, None, [self.p("tasks.eva")], tool="project_artifact_updater")
        self.write("tasks.eva", "x")
        await direct.finish_write(token)
        self.assertEqual(self.saved(did), [])

    async def test_a_chats_turn_saves_them_as_before(self):
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "x"})
        self.assertEqual([r["anchor_seq"] for r in self.saved(self.conv)], [seq])


# ---------------------------------------------------------------------------------------------------------------------
# 5. the storage screen
# ---------------------------------------------------------------------------------------------------------------------

class TestDaemonsOnTheStorageScreen(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.db.models import Conversation, DaemonConfig, Project, User
        from core.db.session import AsyncSessionLocal
        from core.restore.store import RestoreStore
        from utils import workspace as ws
        patcher = patch("config.settings.WORKSPACE_ROOT", ws.WORKSPACE_ROOT)      # the storage report reads this one
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user, self.pid = _uid("u"), str(uuid.uuid4())
        self.daemon, self.pdaemon, self.chat = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@test.local", username=self.user, password_hash="x"))
            db.add(Project(id=self.pid, user_id=self.user, name="p",
                           workspace_path=str(ws.get_user_root(self.user) / "projects" / self.pid)))
            db.add(Conversation(id=self.chat, user_id=self.user, title="My chat"))
            db.add(DaemonConfig(id=self.daemon, user_id=self.user, name="digest"))
            db.add(DaemonConfig(id=self.pdaemon, user_id=self.user, name="p-sync", project_id=self.pid))
            await db.commit()
        self.scratch = {}
        for cid, project in ((self.daemon, None), (self.pdaemon, self.pid), (self.chat, None)):
            ref = StreamRef.conversation(self.user, cid, project)
            await RecordWriter(ref).event("note", {"text": "x"})
            RestoreStore(get_backend().folder(ref)).save(0, os.path.join("x", cid), "file", data=b"before" * 100)
            base = ws.get_user_root(self.user)
            folder = (base / "projects" / project if project else base) / "conversations" / cid
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "state.txt").write_text("kept between runs", encoding="utf-8")
            self.scratch[cid] = folder

    def request(self, **kw):
        from api import storage
        return storage.ClearRequest(**kw)

    async def preview(self, **kw):
        from api import storage
        out = await storage.clear_preview(self.request(**kw), auth={"user_id": self.user})
        return {i.conversation_id: i for i in out.items}

    def names(self, sectors, key):
        return {t.id: t.name for s in sectors if s.key == key for t in s.top}

    async def test_a_daemon_is_named(self):
        from api import storage
        account = await storage.account_storage(auth={"user_id": self.user})
        for key in ("restore_points", "scratch"):
            names = self.names(account.sectors, key)
            self.assertEqual((names[self.daemon], names[self.chat]), ("Daemon digest", "My chat"), key)
        project = await storage.project_storage(self.pid, auth={"user_id": self.user})
        self.assertEqual(self.names(project.sectors, "restore_points")[self.pdaemon], "Daemon p-sync")
        scratch = [s for s in project.sectors if s.key == "scratch"][0]
        self.assertNotIn("automatically", scratch.note)

    async def test_the_preview_notes_read_right_for_a_daemon_and_use_the_apps_names(self):
        from api import storage
        out = await storage.clear_preview(self.request(what=["restore_points", "scratch"], conversation_ids=[self.daemon]),
                                          auth={"user_id": self.user})
        text = " ".join(out.notes)
        self.assertEqual(len(out.notes), 2)
        for stale in ("these conversations", "the conversation", "Promote"):
            self.assertNotIn(stale, text)
        self.assertIn('"Move to project"', text)

    async def test_the_row_can_be_cleared(self):
        from api import storage
        shown = await self.preview(what=["restore_points"], conversation_ids=[self.daemon])
        self.assertEqual((list(shown), shown[self.daemon].name), ([self.daemon], "Daemon digest"))
        out = await storage.clear_apply(storage.ClearApplyRequest(what=["restore_points"], conversation_ids=[self.daemon], confirm=True),
                                        auth={"user_id": self.user})
        self.assertGreater(out.bytes_freed, 0)
        self.assertEqual(await self.preview(what=["restore_points"], conversation_ids=[self.daemon]), {})
        self.assertIn(self.chat, await self.preview(what=["restore_points"], conversation_ids=[self.chat]))

    async def test_clearing_a_project_takes_its_daemons_restore_points_but_not_their_files(self):
        shown = await self.preview(what=["restore_points", "scratch"], project_id=self.pid)
        self.assertEqual(list(shown), [self.pdaemon])
        self.assertIsNotNone(shown[self.pdaemon].restore_points)
        self.assertIsNone(shown[self.pdaemon].scratch)
        self.assertEqual(await self.preview(what=["scratch"], project_id=self.pid), {})

    async def test_naming_a_daemon_offers_its_files_too(self):
        shown = await self.preview(what=["scratch"], conversation_ids=[self.pdaemon])
        self.assertIsNotNone(shown[self.pdaemon].scratch)

    async def test_clearing_by_age_leaves_daemons_files(self):
        import time
        old = time.time() - 90 * 86400
        for folder in self.scratch.values():
            os.utime(folder / "state.txt", (old, old))
        self.assertEqual(list(await self.preview(what=["scratch"], older_than_days=30)), [self.chat])

    async def test_a_running_daemon_is_skipped(self):
        from api import storage
        from core.execution.models import ExecutionStatus
        from core.execution import execution_registry
        busy = SimpleNamespace(status=ExecutionStatus.RUNNING)
        with patch.object(execution_registry, "get_latest", side_effect=lambda cid: busy if cid == self.daemon else None):
            out = await storage.clear_apply(
                storage.ClearApplyRequest(what=["restore_points"], conversation_ids=[self.daemon], confirm=True),
                auth={"user_id": self.user})
        self.assertEqual((out.skipped_running, out.cleared), ([self.daemon], []))

    async def test_somebody_elses_daemon_is_not_named_or_cleared(self):
        from api import storage
        from core.execution import execution_registry
        from core.execution.models import ExecutionStatus
        with patch.object(execution_registry, "get_latest", return_value=SimpleNamespace(status=ExecutionStatus.RUNNING)):
            out = await storage.clear_preview(self.request(what=["restore_points"], conversation_ids=[self.daemon]),
                                              auth={"user_id": _uid("other")})
        self.assertEqual((out.items, out.skipped_running), ([], []))                # not even that it is running


if __name__ == "__main__":
    unittest.main()
