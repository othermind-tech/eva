"""
Scratch space per owner of work (P-27, decisions of 2026-12-07): core/scratch.py and where it is wired in.

Part 1, the scratch areas and their lifetimes: a chat's, a helper's (inside its parent's), a daemon run's; the prompt line (a relative
path) and EVA_SCRATCH; the model clears its own (a chat's to the trash, a daemon run's deleted; a running helper's never); a daemon
run that ends well leaves nothing; expiry; deleting a chat or a daemon; moving a chat; forks and restore scans skip it; storage counts
it apart; the trash puts it back.
Part 2, the rule: own scratch read and write, the scratch of chats started from its task cards read only, nothing else, enforced by
the dispatcher for the file and search tools; search from outside never enters scratch; a cleared file says so.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import config.settings as settings
from core import scratch
from core.storage import trash
from utils.workspace import get_user_root


def run_of(user, conv=None, *, project=None, mode="conversational", ex=None, **over):
    base = dict(user_id=user, conversation_id=conv or f"c{uuid.uuid4().hex}", project_workspace=project, execution_mode=mode,
                execution_id=ex or f"e{uuid.uuid4().hex}", cancel_token=SimpleNamespace(cancelled=False))
    base.update(over)
    return SimpleNamespace(**base)


def write(path: pathlib.Path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.user = f"sc{uuid.uuid4().hex[:8]}"
        self.project = str(get_user_root(self.user) / "projects" / "p1")
        pathlib.Path(self.project).mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------------------------------------------------
# 1. where
# ---------------------------------------------------------------------------------------------------------------------

class TestWhere(Base):

    def test_short_safe_names(self):
        self.assertEqual(scratch.slug("3F2A-9B71-ffff"), "3f2a9b71")
        self.assertEqual(scratch.slug("../../etc"), "etc")
        self.assertEqual(scratch.slug(""), "x")
        self.assertEqual(scratch.slug("Researcher Agent", 24), "researcheragent")

    def test_the_layout(self):
        self.assertEqual(scratch.chat_rel("abcdef123456"), ".eva/scratch/chats/abcdef12")
        self.assertEqual(scratch.run_rel("d1234567890", "r9876543210"), ".eva/scratch/daemons/d1234567/runs/r9876543")
        self.assertEqual(scratch.helper_rel(".eva/scratch/chats/abcdef12", "researcher", "call_77xyz"),
                         ".eva/scratch/chats/abcdef12/agents/researcher-call77")

    def test_a_chat_in_a_project_and_a_chat_without_one(self):
        in_project = run_of(self.user, "c1aaaaaaaa", project=self.project)
        self.assertEqual(scratch.own_dir(in_project, make=False), pathlib.Path(self.project) / ".eva/scratch/chats/c1aaaaaa")
        alone = run_of(self.user, "c2bbbbbbbb")
        self.assertEqual(scratch.own_dir(alone, make=False),
                         get_user_root(self.user) / "conversations" / "c2bbbbbbbb" / ".eva/scratch/chats/c2bbbbbb")

    def test_a_daemon_run_has_its_own(self):
        run = run_of(self.user, "d1dddddddd", project=self.project, mode="daemon", ex="r1rrrrrrrr")
        self.assertEqual(scratch.own_rel(run), ".eva/scratch/daemons/d1dddddd/runs/r1rrrrrr")

    def test_a_helper_uses_its_own_while_it_runs(self):
        run = run_of(self.user, "c1aaaaaaaa", project=self.project)
        run.scratch_rel = scratch.helper_rel(scratch.base_rel(run), "coder", "call1")
        self.assertTrue(scratch.own_rel(run).endswith("/agents/coder-call1"))

    def test_attach_makes_it_and_keeps_it_out_of_git(self):
        run = run_of(self.user, project=self.project)
        rel = scratch.attach(run)
        self.assertTrue((pathlib.Path(self.project) / rel).is_dir())
        self.assertEqual(run.scratch_rel, rel)
        ignore = (pathlib.Path(self.project) / ".eva" / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("scratch/", ignore)
        scratch.attach(run_of(self.user, project=self.project))
        self.assertEqual((pathlib.Path(self.project) / ".eva" / ".gitignore").read_text(encoding="utf-8").count("scratch/"), 1)

    def test_an_existing_ignore_file_keeps_its_lines(self):
        write(pathlib.Path(self.project) / ".eva" / ".gitignore", "notes.tmp")
        scratch.attach(run_of(self.user, project=self.project))
        text = (pathlib.Path(self.project) / ".eva" / ".gitignore").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("notes.tmp\n"))
        self.assertIn("scratch/", text)

    def test_attach_never_raises_and_makes_nothing_without_an_owner(self):
        self.assertIsNone(scratch.attach(SimpleNamespace()))
        with patch.object(scratch, "base_rel", side_effect=RuntimeError("x")):
            self.assertIsNone(scratch.attach(run_of(self.user)))

    def test_a_stand_in_object_never_becomes_a_folder(self):
        # found after the full suite: a test's MagicMock run made folders named after itself in the backend folder
        from unittest.mock import MagicMock
        before = set(os.listdir(os.getcwd()))
        self.assertIsNone(scratch.attach(MagicMock()))
        mock_run = MagicMock()
        mock_run.user_id, mock_run.execution_mode = self.user, "daemon"
        scratch.attach(mock_run)                                                            # a real user, but no real folder or ids
        self.assertEqual(set(os.listdir(os.getcwd())) - before, set())
        self.assertNotIn("MagicMock", str(scratch.own_dir(mock_run, make=False)))


class TestWhatTheModelAndScriptsAreTold(Base):

    def test_the_prompt_line_is_relative_and_says_how_long_it_lasts(self):
        line = scratch.prompt_line(".eva/scratch/chats/ab12cd34")
        self.assertIn("`.eva/scratch/chats/ab12cd34/`", line)
        self.assertIn("EVA_SCRATCH", line)
        self.assertIn("scratch_clear", line)
        self.assertIn(f"{settings.SCRATCH_CHAT_DAYS} days", line)
        self.assertIn("never here", line)
        self.assertNotIn(self.user, line)
        self.assertNotIn(":\\", line)
        self.assertIn("when this run ends", scratch.prompt_line(".eva/scratch/daemons/x/runs/y", daemon_run=True))
        self.assertEqual(scratch.prompt_line(None), "")

    def test_scripts_and_commands_get_the_full_path(self):
        run = run_of(self.user, project=self.project)
        env = scratch.env_for(run)
        self.assertEqual(pathlib.Path(env["EVA_SCRATCH"]), scratch.own_dir(run, make=False))
        # not made here (inside a tool call a new folder would count as the command's change): the run's start makes it
        self.assertFalse(pathlib.Path(env["EVA_SCRATCH"]).exists())
        scratch.attach(run)
        self.assertTrue(pathlib.Path(scratch.env_for(run)["EVA_SCRATCH"]).is_dir())
        self.assertEqual(scratch.env_for(None), {})

    def test_a_shell_command_sees_it(self):
        from core.shell.executor import ShellExecutor
        run = run_of(self.user, project=self.project)
        out = asyncio.run(ShellExecutor.run(cmd=["python", "-c", "import os; print(os.environ.get('EVA_SCRATCH', 'none'))"],
                                            conversation_id=run.conversation_id, user_id=self.user, project_workspace=self.project,
                                            extra_env=scratch.env_for(run)))
        self.assertEqual(pathlib.Path(out["stdout"].strip()), scratch.own_dir(run, make=False))

    def test_the_chat_prompt_gets_the_line_only_with_tools_that_write(self):
        from core.execution.worker import _scratch_line_for
        run = run_of(self.user, project=self.project)
        self.assertIn("Scratch folder", _scratch_line_for(run, SimpleNamespace(tools={"shell": 1, "read_file": 1})))
        self.assertEqual(_scratch_line_for(run, SimpleNamespace(tools={"web_search": 1})), "")
        self.assertIn("Scratch folder", _scratch_line_for(run, SimpleNamespace(tools={"web_search": 1}, _is_progressive=True)))
        self.assertIn("Scratch folder", _scratch_line_for(run, SimpleNamespace(tools={})))

    def test_the_environment_block_carries_it(self):
        from core.execution.worker_context import _build_environment_context
        block = _build_environment_context({}, "project", "- **Scratch folder:** `x/`")
        self.assertIn("- **Scratch folder:** `x/`", block)
        self.assertNotIn("Scratch folder", _build_environment_context({}, "project"))


# ---------------------------------------------------------------------------------------------------------------------
# 2. clearing
# ---------------------------------------------------------------------------------------------------------------------

class TestClearing(Base):

    def setUp(self):
        super().setUp()
        self.run = run_of(self.user, project=self.project)
        self.own = scratch.own_dir(self.run)
        write(self.own / "raw.csv", "a,b\n1,2")
        write(self.own / "downloads" / "page.html", "<html>")

    def test_a_chats_cleared_files_go_to_the_trash(self):
        out = scratch.clear(self.run, ["raw.csv"])
        self.assertEqual((out["cleared"], out["to_trash"]), (["raw.csv"], True))
        self.assertFalse((self.own / "raw.csv").exists())
        self.assertTrue((self.own / "downloads").exists())
        entries = trash.list_entries(self.user)
        self.assertEqual([e.kind for e in entries], ["scratch"])

    def test_a_path_as_the_prompt_gives_it_works_too(self):
        out = scratch.clear(self.run, [f"{scratch.own_rel(self.run)}/downloads"])
        self.assertEqual(out["cleared"], ["downloads"])

    def test_everything_empties_it_but_keeps_the_folder(self):
        out = scratch.clear(self.run, everything=True)
        self.assertEqual(sorted(out["cleared"]), ["downloads", "raw.csv"])
        self.assertTrue(self.own.is_dir())
        self.assertEqual(list(self.own.iterdir()), [])

    def test_naming_the_scratch_folder_itself_clears_its_contents(self):
        out = scratch.clear(self.run, ["."])
        self.assertEqual(sorted(out["cleared"]), ["downloads", "raw.csv"])
        self.assertTrue(self.own.is_dir())

    def test_anything_outside_is_refused(self):
        sibling = scratch.own_dir(run_of(self.user, project=self.project))
        write(sibling / "theirs.txt")
        write(pathlib.Path(self.project) / "src" / "app.py")
        out = scratch.clear(self.run, ["../../chats/" + sibling.name + "/theirs.txt", str(pathlib.Path(self.project) / "src" / "app.py"),
                                       "../../../../src/app.py", ""])
        self.assertEqual(out["cleared"], [])
        self.assertEqual(len(out["skipped"]), 4)
        self.assertTrue((sibling / "theirs.txt").exists())
        self.assertTrue((pathlib.Path(self.project) / "src" / "app.py").exists())
        self.assertIn("outside your scratch", out["skipped"][0]["why"])

    def test_a_missing_file_is_reported_not_an_error(self):
        out = scratch.clear(self.run, ["gone.txt"])
        self.assertEqual(out["skipped"][0]["why"], "not found (it may already be cleared)")

    def test_a_daemon_runs_files_are_deleted(self):
        run = run_of(self.user, "d1", project=self.project, mode="daemon")
        own = scratch.own_dir(run)
        write(own / "dump.json", "{}")
        out = scratch.clear(run, everything=True)
        self.assertEqual((out["cleared"], out["to_trash"]), (["dump.json"], False))
        self.assertEqual(trash.list_entries(self.user), [])

    def test_a_running_helpers_scratch_is_never_touched(self):
        helper = self.own / "agents" / "coder-call1"
        write(helper / "work.txt")
        scratch.helper_started(helper)
        try:
            out = scratch.clear(self.run, everything=True)
            self.assertTrue((helper / "work.txt").exists())
            self.assertIn("still running", next(s["why"] for s in out["skipped"] if s["path"] == "agents"))
        finally:
            scratch.helper_finished(helper)
        out = scratch.clear(self.run, ["agents"])
        self.assertEqual(out["cleared"], ["agents"])

    def test_a_helper_clears_its_own_while_it_runs(self):
        self.run.scratch_rel = scratch.helper_rel(scratch.base_rel(self.run), "coder", "call1")
        helper = scratch.own_dir(self.run)
        write(helper / "w.txt")
        scratch.helper_started(helper)
        try:
            self.assertEqual(scratch.clear(self.run, ["w.txt"])["cleared"], ["w.txt"])
            out = scratch.clear(self.run, ["../../raw.csv"])                       # its parent's: refused
            self.assertEqual(out["cleared"], [])
        finally:
            scratch.helper_finished(helper)

    def test_too_large_for_the_trash_stays(self):
        with patch.object(settings, "CLEANUP_TRASH_MAX_ITEM_MB", 0):
            out = scratch.clear(self.run, ["raw.csv"])
        self.assertEqual(out["cleared"], [])
        self.assertIn("too large", out["skipped"][0]["why"])
        self.assertTrue((self.own / "raw.csv").exists())

    def test_a_cleared_file_is_found_in_the_trash_by_its_path(self):
        scratch.clear(self.run, ["raw.csv"])
        self.assertRegex(scratch.cleared_into_trash(self.user, self.own / "raw.csv") or "", r"^\d{4}-\d{2}-\d{2}$")
        self.assertIsNone(scratch.cleared_into_trash(self.user, self.own / "never.txt"))


# ---------------------------------------------------------------------------------------------------------------------
# 3. the tool, and who gets it
# ---------------------------------------------------------------------------------------------------------------------

class TestTheTool(Base):

    def tool(self, run):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        t = DefaultToolRegistry.all()["scratch_clear"]()
        t.execution = run
        return t

    def test_it_clears_and_reports(self):
        run = run_of(self.user, project=self.project)
        write(scratch.own_dir(run) / "a.txt")
        out = asyncio.run(self.tool(run).run({"paths": ["a.txt", "b.txt"]})).result
        self.assertEqual((out["cleared"], out["where"]), (["a.txt"], "trash (the user can restore it)"))
        self.assertEqual(out["not_cleared"][0]["path"], "b.txt")

    def test_a_parent_clears_a_child_chats_scratch_through_the_tool(self):
        parent = run_of(self.user, project=self.project)
        child = scratch.own_dir(run_of(self.user, project=self.project))
        write(child / "out.csv")
        rel = os.path.relpath(child / "out.csv", self.project).replace("\\", "/")
        with patch.object(scratch, "child_chats", new=AsyncMock(return_value=[(child, False)])):
            out = asyncio.run(self.tool(parent).run({"paths": [rel]})).result
        self.assertEqual(len(out["cleared"]), 1)
        self.assertFalse((child / "out.csv").exists())
        with patch.object(scratch, "child_chats", new=AsyncMock(return_value=[])):          # not its child: refused
            write(child / "again.csv")
            out = asyncio.run(self.tool(parent).run({"paths": [rel.replace("out.csv", "again.csv")]})).result
        self.assertEqual(out["cleared"], [])

    def test_it_needs_something_to_clear_and_a_run(self):
        run = run_of(self.user, project=self.project)
        self.assertIn("name the 'paths'", asyncio.run(self.tool(run).run({})).result["error"])
        t = self.tool(None)
        self.assertIn("no run is active", asyncio.run(t.run({"everything": True})).result["error"])

    def test_a_failure_is_an_error_result(self):
        run = run_of(self.user, project=self.project)
        with patch.object(scratch, "clear", side_effect=RuntimeError("disk")):
            self.assertIn("could not clear", asyncio.run(self.tool(run).run({"everything": True})).result["error"])

    def test_it_never_asks_for_approval_and_daemons_and_helpers_that_write_get_it(self):
        from core.tools.base import ToolAuthority
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        self.assertEqual(DefaultToolRegistry.all()["scratch_clear"].authority, ToolAuthority.READ_ONLY)
        for allowed, expected in (({"shell"}, True), ({"write_file"}, True), ({"background_process"}, True), ({"web_search"}, False), (set(), False)):
            with self.subTest(allowed=allowed):
                self.assertEqual("scratch_clear" in UserToolRegistry(default_tools=True, allowed_default_tools=allowed).tools, expected)
        self.assertIn("scratch_clear", UserToolRegistry(default_tools=True, execution_mode="conversational").tools)


# ---------------------------------------------------------------------------------------------------------------------
# 4. the read rule
# ---------------------------------------------------------------------------------------------------------------------

class TestTheRule(Base):

    def setUp(self):
        super().setUp()
        self.parent = run_of(self.user, project=self.project)
        self.own = scratch.own_dir(self.parent)
        self.sibling = scratch.own_dir(run_of(self.user, project=self.project))
        write(self.sibling / "secret.txt")
        self.child = scratch.own_dir(run_of(self.user, project=self.project))
        write(self.child / "result.csv")

    def deny(self, path, write=False, children=()):
        with patch.object(scratch, "child_chats", new=AsyncMock(return_value=list(children))):
            return asyncio.run(scratch.access_denial(self.parent, path, write=write, shown="p"))

    def test_outside_scratch_is_not_this_rules_business(self):
        self.assertIsNone(self.deny(pathlib.Path(self.project) / "src" / "a.py", write=True))

    def test_own_scratch_read_and_write(self):
        self.assertIsNone(self.deny(self.own / "x.txt", write=True))
        self.assertIsNone(self.deny(self.own / "agents" / "h-1" / "y.txt"))       # its helpers' sits inside

    def test_a_siblings_is_refused_both_ways(self):
        self.assertIn("another run's scratch", self.deny(self.sibling / "secret.txt"))
        self.assertIn("another run's scratch", self.deny(self.sibling / "new.txt", write=True))

    def test_the_scratch_root_itself_is_refused(self):
        self.assertIsNotNone(self.deny(pathlib.Path(self.project) / ".eva" / "scratch"))
        self.assertIsNotNone(self.deny(pathlib.Path(self.project) / ".eva" / "scratch" / "chats"))
        # found live 2026-12-09: it is not "another run's" folder; it holds them
        self.assertIn("holds the scratch folders of other runs", self.deny(pathlib.Path(self.project) / ".eva" / "scratch"))
        self.assertIn("another run's scratch", self.deny(self.sibling / "secret.txt"))

    def test_a_child_chat_is_read_only(self):
        kids = [(self.child, False)]
        self.assertIsNone(self.deny(self.child / "result.csv", children=kids))
        self.assertIn("another run's scratch", self.deny(self.child / "result.csv", write=True, children=kids))

    def test_a_helper_cannot_read_its_parents(self):
        helper = run_of(self.user, self.parent.conversation_id, project=self.project)
        helper.scratch_rel = scratch.helper_rel(scratch.base_rel(helper), "coder", "c1")
        with patch.object(scratch, "child_chats", new=AsyncMock(return_value=[])):
            why = asyncio.run(scratch.access_denial(helper, self.own / "x.txt", write=False, shown="x"))
        self.assertIn("another run's scratch", why)
        self.assertIn("/agents/coder-c1/", why)                                        # it is told its own

    def test_the_message_never_shows_a_full_path(self):
        why = self.deny(self.sibling / "secret.txt")
        self.assertNotIn(self.user, why)

    def test_a_cleared_file_says_so_instead_of_not_found(self):
        write(self.own / "data.csv")
        scratch.clear(self.parent, ["data.csv"])
        why = self.deny(self.own / "data.csv")
        self.assertIn("was cleared from your scratch", why)
        self.assertIn("Do not look for it again", why)
        self.assertIsNone(self.deny(self.own / "never-made.csv"))                     # never there: the tool says not found as usual


class TestTheRuleThroughTheDispatcher(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from config.settings import _USER_SESSIONS, set_user_session
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        self.user = f"sd{uuid.uuid4().hex[:8]}"
        self.project = str(get_user_root(self.user) / "projects" / "p1")
        pathlib.Path(self.project).mkdir(parents=True, exist_ok=True)
        set_user_session(self.user, provider="p", model="m", tool_approval_mode="auto")
        self.addCleanup(_USER_SESSIONS.pop, self.user, None)
        self.reg = UserToolRegistry(default_tools=True, execution_mode="conversational")
        self.run = run_of(self.user, project=self.project, user_registry=self.reg, parent_project_id=None)
        self.own = scratch.own_dir(self.run)
        self.other = scratch.own_dir(run_of(self.user, project=self.project))
        write(self.other / "theirs.txt", "THEIRS")
        write(self.own / "mine.txt", "MINE")
        write(pathlib.Path(self.project) / "src" / "app.py", "print('APP')")

    async def call(self, tool, args):
        from core.tools.dispatcher import ToolDispatcher
        with patch.object(scratch, "child_chats", new=AsyncMock(return_value=[])):
            return await ToolDispatcher.execute_tool(call_id="c1", tool_name=tool, arguments=args, tool_classes=self.reg.all_tools(),
                                                     execution_metadata={"execution": self.run})

    async def test_reading_anothers_scratch_is_refused_and_ones_own_works(self):
        rel_other = os.path.relpath(self.other / "theirs.txt", self.project).replace("\\", "/")
        refused = await self.call("read_file", {"path": rel_other})
        self.assertEqual(getattr(refused.status, "value", refused.status), "failure")
        self.assertIn("another run's scratch", refused.error_message)
        self.assertTrue(refused.metadata["scratch_boundary"])
        mine = await self.call("read_file", {"path": f"{scratch.own_rel(self.run)}/mine.txt"})
        self.assertIn("MINE", str(mine.output))

    async def test_a_child_chats_scratch_is_read_only_through_the_tools(self):
        child = scratch.own_dir(run_of(self.user, project=self.project))
        write(child / "out.csv", "CHILD")
        rel = os.path.relpath(child / "out.csv", self.project).replace("\\", "/")
        from core.tools.dispatcher import ToolDispatcher
        with patch.object(scratch, "child_chats", new=AsyncMock(return_value=[(child, False)])):
            read = await ToolDispatcher.execute_tool(call_id="r", tool_name="read_file", arguments={"path": rel},
                                                     tool_classes=self.reg.all_tools(), execution_metadata={"execution": self.run})
            written = await ToolDispatcher.execute_tool(call_id="w", tool_name="write_file", arguments={"path": rel, "content": "x"},
                                                        tool_classes=self.reg.all_tools(), execution_metadata={"execution": self.run})
        self.assertIn("CHILD", str(read.output))
        self.assertIn("another run's scratch", written.error_message)
        self.assertEqual((child / "out.csv").read_text(encoding="utf-8"), "CHILD")

    async def test_writing_into_anothers_scratch_is_refused(self):
        rel = os.path.relpath(self.other / "new.txt", self.project).replace("\\", "/")
        refused = await self.call("write_file", {"path": rel, "content": "x"})
        self.assertIn("another run's scratch", refused.error_message)
        self.assertFalse((self.other / "new.txt").exists())

    async def test_search_from_the_project_never_enters_scratch_and_inside_ones_own_it_does(self):
        everywhere = await self.call("search_files", {"path": ".", "pattern": "THEIRS|MINE|APP"})
        found_in = [m["text"] for m in everywhere.output["matches"]]
        self.assertEqual(found_in, ["print('APP')"])                                  # nothing from any scratch, own or not
        inside = await self.call("search_files", {"path": scratch.own_rel(self.run), "pattern": "MINE"})
        self.assertEqual([m["text"] for m in inside.output["matches"]], ["MINE"])
        found = await self.call("find_files", {"path": ".", "pattern": "*.txt"})
        self.assertNotIn("theirs.txt", str(found.output))


class TestChildChats(unittest.IsolatedAsyncioTestCase):
    """A chat started from a task card (P-25) is a child of the chat that offered it."""

    async def test_the_parent_finds_its_children_and_whether_they_run(self):
        from core import task_suggestions as cards
        from core.db.repository import DBRepo, ProjectRepo
        from core.db.session import AsyncSessionLocal
        user = f"ch{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            pid = (await ProjectRepo.create(db, user_id=user, name="p", workspace_path=None)).id
            parent = await DBRepo.create_conversation(db, user_id=user, title="parent", project_id=pid)
            child = await DBRepo.create_conversation(db, user_id=user, title="child", project_id=pid)
            other = await DBRepo.create_conversation(db, user_id=user, title="unrelated")
        card, _ = await cards.create(user_id=user, conversation_id=parent.id, execution_id="e1", project_id=pid, title="t", description="",
                                     prompt="p")
        await cards.claim_for_start(card["id"], user_id=user)
        await cards.started(card["id"], conversation_id=child.id, execution_id=None)
        run = run_of(user, parent.id)
        with patch.object(scratch, "_has_run_going", new=AsyncMock(return_value=False)):
            kids = await scratch.child_chats(run)
        self.assertEqual(len(kids), 1)
        self.assertEqual(kids[0][0], scratch.chat_dir(user, child.id, scratch.project_folder(user, pid, None)))
        self.assertFalse(kids[0][1])
        self.assertEqual(await scratch.child_chats(run_of(user, other.id)), [])
        self.assertEqual(await scratch.child_chats(run_of(user, parent.id, mode="daemon")), [])

    async def test_a_parent_clears_a_finished_childs_scratch_but_not_a_running_ones(self):
        user = f"ch{uuid.uuid4().hex[:8]}"
        folder = get_user_root(user) / "projects" / "p1"
        parent = run_of(user, project=str(folder))
        child_dir = scratch.own_dir(run_of(user, project=str(folder)))
        write(child_dir / "out.csv")
        rel = os.path.relpath(child_dir / "out.csv", folder).replace("\\", "/")
        busy = scratch.clear(parent, [rel], children=[(child_dir, True)])
        self.assertEqual(busy["cleared"], [])
        self.assertIn("run going", busy["skipped"][0]["why"])
        done = scratch.clear(parent, [rel], children=[(child_dir, False)])
        self.assertEqual(len(done["cleared"]), 1)
        self.assertTrue(done["to_trash"])
        self.assertFalse((child_dir / "out.csv").exists())
        everything = scratch.clear(parent, everything=True, children=[(child_dir, False)])    # "everything" is only one's own
        self.assertEqual(everything["cleared"], [])

    async def test_a_run_whose_state_cannot_be_read_counts_as_running(self):
        with patch("core.execution.redis_registry.redis_execution_registry.connect", new=AsyncMock(side_effect=RuntimeError("x"))):
            self.assertTrue(await scratch._has_run_going("c"))


# ---------------------------------------------------------------------------------------------------------------------
# 5. lifetimes: a daemon run's end, deletes, moves, expiry
# ---------------------------------------------------------------------------------------------------------------------

class TestLifetimes(Base):

    def test_a_daemon_run_that_ended_well_leaves_nothing_and_a_failed_one_keeps_its_scratch(self):
        good = run_of(self.user, "d1", project=self.project, mode="daemon")
        write(scratch.own_dir(good) / "dump.json")
        scratch.finish_daemon_run(good, True)
        self.assertFalse(scratch.own_dir(good, make=False).exists())
        bad = run_of(self.user, "d1", project=self.project, mode="daemon")
        write(scratch.own_dir(bad) / "dump.json")
        scratch.finish_daemon_run(bad, False)
        self.assertTrue((scratch.own_dir(bad, make=False) / "dump.json").exists())

    def test_deleting_a_chat_or_a_daemon_removes_its_scratch(self):
        chat = run_of(self.user, "cdel1234", project=self.project)
        write(scratch.own_dir(chat) / "a.txt")
        self.assertGreater(scratch.remove_chat(self.user, "cdel1234", self.project), 0)
        self.assertFalse(scratch.own_dir(chat, make=False).exists())
        daemon_run = run_of(self.user, "ddel1234", project=self.project, mode="daemon")
        write(scratch.own_dir(daemon_run) / "b.txt")
        scratch.remove_daemon(self.user, "ddel1234", self.project)
        self.assertFalse((pathlib.Path(self.project) / scratch.daemon_rel("ddel1234")).exists())
        self.assertEqual(scratch.remove_chat(self.user, "nothing", self.project), 0)

    def test_deleting_every_chat_removes_the_chats_scratch_in_each_project(self):
        write(scratch.own_dir(run_of(self.user, project=self.project)) / "a.txt")
        daemon = run_of(self.user, "dkeep123", project=self.project, mode="daemon")
        write(scratch.own_dir(daemon) / "b.txt")
        scratch.remove_all_chats([self.project])
        self.assertFalse((pathlib.Path(self.project) / scratch.REL_ROOT / "chats").exists())
        self.assertTrue((scratch.own_dir(daemon, make=False) / "b.txt").exists())          # a daemon's is not a chat's

    def test_a_chat_moved_into_a_project_takes_its_scratch(self):
        alone = run_of(self.user, "cmove123")
        write(scratch.own_dir(alone) / "data.csv", "1")
        self.assertTrue(scratch.move_chat(self.user, "cmove123", None, self.project))
        moved = pathlib.Path(self.project) / scratch.chat_rel("cmove123") / "data.csv"
        self.assertEqual(moved.read_text(encoding="utf-8"), "1")
        self.assertFalse(scratch.chat_dir(self.user, "cmove123", None).exists())
        self.assertTrue(scratch.move_chat(self.user, "cmove123", None, self.project))        # nothing left: fine

    def test_a_move_merges_and_never_overwrites(self):
        alone = run_of(self.user, "cmerge12")
        write(scratch.own_dir(alone) / "same.txt", "old")
        write(scratch.own_dir(alone) / "new.txt", "new")
        write(pathlib.Path(self.project) / scratch.chat_rel("cmerge12") / "same.txt", "already")
        ok = scratch.move_chat(self.user, "cmerge12", None, self.project)
        target = pathlib.Path(self.project) / scratch.chat_rel("cmerge12")
        self.assertFalse(ok)                                                             # one item could not move
        self.assertEqual((target / "same.txt").read_text(encoding="utf-8"), "already")
        self.assertEqual((target / "new.txt").read_text(encoding="utf-8"), "new")


class TestExpiry(Base):

    def owners(self, chats=None, daemons=None):
        return {"chats": chats or {}, "daemons": daemons or {}, "projects": {self.project}}

    def age(self, path: pathlib.Path, days: float):
        when = time.time() - days * 86400
        for p in [path, *path.rglob("*")]:
            os.utime(p, (when, when))

    def test_a_quiet_chats_scratch_goes_to_the_trash_and_a_busy_one_stays(self):
        old, young = "cold1234", "cyoung12"
        write(scratch.chat_dir(self.user, old, self.project) / "a.txt")
        write(scratch.chat_dir(self.user, young, self.project) / "b.txt")
        now = time.time()
        stats = scratch.expire_user(self.user, self.owners({
            old: {"last": now - (settings.SCRATCH_CHAT_DAYS + 1) * 86400, "folder": self.project},
            young: {"last": now - 86400, "folder": self.project}}), now)
        self.assertEqual(stats["chats_trashed"], 1)
        self.assertFalse(scratch.chat_dir(self.user, old, self.project).exists())
        self.assertTrue(scratch.chat_dir(self.user, young, self.project).exists())
        [entry] = trash.list_entries(self.user)
        self.assertEqual((entry.kind, entry.extra["reason"], entry.extra["conversation_id"]), ("scratch", "expired", old))
        self.assertEqual(entry.title, "Scratch files of a chat")                            # no title known: still says whose

    def test_the_trash_item_is_titled_after_the_chat_and_an_empty_folder_just_goes(self):
        write(scratch.chat_dir(self.user, "ctitle12", self.project) / "a.txt")
        (scratch.chat_dir(self.user, "cempty12", self.project)).mkdir(parents=True)
        scratch.expire_user(self.user, self.owners({"ctitle12": {"last": 0.0, "folder": self.project, "title": "Sales report"},
                                                    "cempty12": {"last": 0.0, "folder": self.project, "title": "Empty"}}))
        self.assertEqual([e.title for e in trash.list_entries(self.user)], ["Scratch files of Sales report"])
        self.assertFalse(scratch.chat_dir(self.user, "cempty12", self.project).exists())

    def test_an_expired_chat_scratch_too_large_for_the_trash_stays(self):
        write(scratch.chat_dir(self.user, "cbig1234", self.project) / "a.txt", "x" * 10)
        with patch.object(settings, "CLEANUP_TRASH_MAX_ITEM_MB", 0):
            stats = scratch.expire_user(self.user, self.owners({"cbig1234": {"last": 0.0, "folder": self.project}}))
        self.assertEqual(stats["kept"], 1)
        self.assertTrue(scratch.chat_dir(self.user, "cbig1234", self.project).exists())

    def test_a_chat_without_a_project_expires_the_same_way(self):
        write(scratch.chat_dir(self.user, "calone12", None) / "a.txt")
        stats = scratch.expire_user(self.user, self.owners({"calone12": {"last": 0.0, "folder": None}}))
        self.assertEqual(stats["chats_trashed"], 1)

    def test_scratch_of_a_chat_that_is_gone_is_deleted(self):
        write(scratch.chat_dir(self.user, "cghost12", self.project) / "a.txt")
        stats = scratch.expire_user(self.user, self.owners())
        self.assertEqual(stats["orphans_removed"], 1)
        self.assertFalse(scratch.chat_dir(self.user, "cghost12", self.project).exists())
        self.assertEqual(trash.list_entries(self.user), [])

    def test_a_failed_daemon_runs_scratch_goes_after_some_days(self):
        old = run_of(self.user, "dexp1234", project=self.project, mode="daemon")
        young = run_of(self.user, "dexp1234", project=self.project, mode="daemon")
        write(scratch.own_dir(old) / "a.txt")
        write(scratch.own_dir(young) / "b.txt")
        self.age(scratch.own_dir(old, make=False), settings.SCRATCH_FAILED_RUN_DAYS + 1)
        stats = scratch.expire_user(self.user, self.owners(daemons={"dexp1234": {"folder": self.project}}))
        self.assertEqual(stats["runs_removed"], 1)
        self.assertFalse(scratch.own_dir(old, make=False).exists())
        self.assertTrue(scratch.own_dir(young, make=False).exists())

    def test_a_deleted_daemons_scratch_is_deleted(self):
        write(scratch.own_dir(run_of(self.user, "dgone123", project=self.project, mode="daemon")) / "a.txt")
        stats = scratch.expire_user(self.user, self.owners())
        self.assertEqual(stats["orphans_removed"], 1)

    def test_a_chat_or_daemon_in_use_is_left(self):
        write(scratch.chat_dir(self.user, "cbusy123", self.project) / "a.txt")
        with patch("core.storage.cleaner.is_busy", return_value=True):
            stats = scratch.expire_user(self.user, self.owners({"cbusy123": {"last": 0.0, "folder": self.project}}))
        self.assertEqual(stats["chats_trashed"], 0)
        self.assertTrue(scratch.chat_dir(self.user, "cbusy123", self.project).exists())

    def test_the_daily_pass_reads_the_database_and_runs(self):
        from core.tasks.cleanup import _expire_scratch
        out = asyncio.run(_expire_scratch())
        self.assertIn("chats_trashed", out)


# ---------------------------------------------------------------------------------------------------------------------
# 6. the rest of EVA: forks, restore scans, storage, trash restore, helpers
# ---------------------------------------------------------------------------------------------------------------------

class TestTheRestOfEva(Base):

    def test_a_fork_does_not_copy_scratch_and_a_restore_scan_skips_it(self):
        from core.record.fork_files import _copy
        from core.restore import shell_scan
        src = get_user_root(self.user) / "conversations" / "csrc1234"
        write(src / "notes.md", "keep")
        write(src / ".eva" / "scratch" / "chats" / "csrc1234" / "big.bin", "x")
        write(src / ".eva" / "other.txt", "eva file")
        dst = get_user_root(self.user) / "conversations" / "cdst1234"
        _copy(str(src), str(dst), [])
        self.assertTrue((dst / "notes.md").exists())
        self.assertTrue((dst / ".eva" / "other.txt").exists())
        self.assertFalse((dst / ".eva" / "scratch").exists())
        scan = shell_scan.take([str(src)])
        names = " ".join(str(k) for k in getattr(scan, "files", {}) or {})
        self.assertNotIn("big.bin", names)

    def test_a_user_folder_named_scratch_is_not_skipped(self):
        self.assertFalse(scratch.is_scratch_dir("/p/src", "scratch"))
        self.assertTrue(scratch.is_scratch_dir("/p/.eva", "scratch"))

    def test_storage_counts_scratch_apart_from_the_projects_notes(self):
        from core.storage import usage
        write(pathlib.Path(self.project) / ".eva" / "tasks.eva", "t" * 10)
        write(pathlib.Path(self.project) / ".eva" / "scratch" / "chats" / "c1" / "big.bin", "b" * 1000)
        budget = lambda: usage.Budget(max_entries=100000, max_seconds=60)                              # noqa: E731
        sectors = {s["key"]: s for s in usage.project_sectors(self.user, "p1", self.project, True, budget())}      # a folder of the user's
        with patch.object(usage, "_workspace_root", return_value=get_user_root(self.user).parent):              # EVA's own folder for it
            managed = {s["key"]: s for s in usage.project_sectors(self.user, "p1", None, False, budget())}
        self.assertGreaterEqual(managed["scratch_space"]["bytes"], 1000)
        self.assertLess(managed["notes"]["bytes"], 1000)
        self.assertEqual(sectors["scratch_space"]["label"], "Scratch space")
        self.assertGreaterEqual(sectors["scratch_space"]["bytes"], 1000)
        self.assertLess(sectors["notes"]["bytes"], 1000)

    def test_a_parallel_helper_gets_its_own_scratch_and_is_told(self):
        from tools.default.parallel_delegate_tool import _ExecutionView, _with_scratch_line
        run = run_of(self.user, project=self.project, caller_call_id=None, delegation_depth=0)
        view = _ExecutionView(run, "researcher", "call9#0")
        self.assertTrue(scratch.own_rel(view).startswith(scratch.base_rel(run) + "/agents/researcher-call90"))
        self.assertFalse(hasattr(run, "scratch_rel") and run.scratch_rel == view.scratch_rel)   # the parent's stays its own
        self.assertIn(scratch.own_rel(view), _with_scratch_line("Persona.", view))
        nested = _ExecutionView(view, "checker", "c2")
        self.assertTrue(scratch.own_rel(nested).startswith(scratch.own_rel(view) + "/agents/"))


class TestTrashRestore(unittest.IsolatedAsyncioTestCase):

    async def test_scratch_cleared_from_a_users_own_project_folder_can_be_put_back(self):
        import tempfile
        from core.db.repository import ProjectRepo
        from core.db.session import AsyncSessionLocal
        from core.storage import cleaner_run
        user = f"tr{uuid.uuid4().hex[:8]}"
        own_folder = pathlib.Path(tempfile.mkdtemp(prefix="eva-own-project-"))
        self.addCleanup(__import__("shutil").rmtree, own_folder, True)
        async with AsyncSessionLocal() as db:
            await ProjectRepo.create(db, user_id=user, name="mine", workspace_path=str(own_folder))
        run = run_of(user, project=str(own_folder))
        write(scratch.own_dir(run) / "keep-me.csv", "1")
        scratch.clear(run, ["keep-me.csv"])
        entry = trash.list_entries(user)[0]
        await cleaner_run.restore_item(user, entry.id)
        self.assertTrue((scratch.own_dir(run, make=False) / "keep-me.csv").exists())


if __name__ == "__main__":
    unittest.main()


class TestHelpersThroughDelegate(unittest.IsolatedAsyncioTestCase):
    """delegate_to_agent: the helper is told its own scratch, uses it while it runs (marked running), and the parent's comes back."""

    async def test_a_helper_gets_its_own_scratch_and_the_parent_gets_its_own_back(self):
        from tests.test_delegation_thread_unit import PLAN, make_execution, say
        from config.settings import set_user_session
        from tools.default.delegate_tool import DelegateToAgentTool
        user = f"hd{uuid.uuid4().hex[:8]}"
        parent = await make_execution(user, mode="conversational")
        scratch.attach(parent)
        parent_rel = parent.scratch_rel
        seen = {}

        class Engine:
            def __init__(self, **kw):
                self.execution = kw["execution"]
                seen["prompt"] = kw.get("system_prompt") or ""

            async def call(self, messages, stream=True):
                seen["rel"] = scratch.own_rel(self.execution)
                seen["dir_made"] = scratch.own_dir(self.execution, make=False).is_dir()
                seen["running"] = scratch._key(scratch.own_dir(self.execution, make=False)) in scratch._running
                yield say("done")

        set_user_session(user, provider="openai", model="gpt-x")
        tool = DelegateToAgentTool()
        tool.execution, tool.call_id = parent, "call-42"
        with patch("core.providers.usability.resolve_child_target", return_value=PLAN), patch("core.agent_engine.AgentEngine", Engine):
            await tool.run({"agent_name": "scribe", "task": "write it"})
        self.assertEqual(seen["rel"], scratch.helper_rel(parent_rel, "scribe", "call-42"))
        self.assertIn(f"`{seen['rel']}/`", seen["prompt"])                                # it was told where its own is
        self.assertTrue(seen["dir_made"] and seen["running"])
        self.assertEqual(parent.scratch_rel, parent_rel)                                  # the parent's own again
        self.assertNotIn(scratch._key(pathlib.Path(scratch.own_dir(parent, make=False)) / "agents"), scratch._running)
        self.assertFalse(any("scribe" in k for k in scratch._running))                     # no longer marked running


class TestDeletingThroughTheRealPaths(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.db.models import User
        from core.db.repository import ProjectRepo
        from core.db.session import AsyncSessionLocal
        self.user = f"dl{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@t.local", username=self.user, password_hash="x"))
            await db.commit()
            self.pid = (await ProjectRepo.create(db, user_id=self.user, name="p", workspace_path=None)).id
        self.folder = scratch.project_folder(self.user, self.pid, None)

    async def test_deleting_a_project_chat_removes_its_scratch_in_the_project_folder(self):
        from api.conversation_management import delete_conversation
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            conv = await DBRepo.create_conversation(db, user_id=self.user, title="t", project_id=self.pid)
        mine = scratch.chat_dir(self.user, conv.id, self.folder)
        other = scratch.chat_dir(self.user, "someotherchat", self.folder)
        write(mine / "a.txt")
        write(other / "b.txt")
        async with AsyncSessionLocal() as db:
            await delete_conversation(conv.id, None, auth={"user_id": self.user}, db=db)
        self.assertFalse(mine.exists())
        self.assertTrue(other.exists())

    async def test_deleting_every_chat_removes_the_chats_scratch_everywhere(self):
        from api.conversation_management import delete_all_conversations
        from core.db.session import AsyncSessionLocal
        write(scratch.chat_dir(self.user, "anychat1", self.folder) / "a.txt")
        async with AsyncSessionLocal() as db:
            await delete_all_conversations(body=None, auth={"user_id": self.user}, db=db)
        self.assertFalse((pathlib.Path(self.folder) / scratch.REL_ROOT / "chats").exists())

    async def test_deleting_a_daemon_removes_its_runs_scratch(self):
        from core.daemons.registry import daemon_registry
        d = await daemon_registry.upsert(self.user, {"name": "nightly", "description": "d", "trigger_message": "go", "project_id": self.pid,
                                                     "run_interval_seconds": 3600})
        write(pathlib.Path(self.folder) / scratch.run_rel(d.id, "run1") / "dump.json")
        self.assertTrue(await daemon_registry.delete(self.user, "nightly"))
        self.assertFalse((pathlib.Path(self.folder) / scratch.daemon_rel(d.id)).exists())


class TestMovingThroughTheRealEndpoint(unittest.IsolatedAsyncioTestCase):

    async def test_a_chat_moved_into_a_project_takes_its_scratch_and_its_files_go_as_before(self):
        from api import conversation_management as api
        from core.db.models import Conversation, Project, User
        from core.db.session import AsyncSessionLocal
        user, conv, pid = f"mv{uuid.uuid4().hex[:8]}", f"cv{uuid.uuid4().hex[:8]}", f"p{uuid.uuid4().hex[:8]}"
        folder = get_user_root(user) / "projects" / pid
        async with AsyncSessionLocal() as db:
            db.add(User(id=user, email=f"{user}@t.local", username=user, password_hash="x"))
            db.add(Conversation(id=conv, user_id=user, title="t"))
            db.add(Project(id=pid, user_id=user, name=pid, workspace_path=str(folder)))
            await db.commit()
        alone = run_of(user, conv)
        write(scratch.own_dir(alone) / "raw.csv", "1")
        write(get_user_root(user) / "conversations" / conv / "report.md", "keep")
        async with AsyncSessionLocal() as db:
            await api.promote_conversation_files(conv, api.PromoteFilesRequest(project_id=pid), auth={"user_id": user}, db=db)
        self.assertEqual((folder / scratch.chat_rel(conv) / "raw.csv").read_text(encoding="utf-8"), "1")
        self.assertTrue((folder / "report.md").exists())                                  # the chat's own files moved as before
        self.assertFalse((folder / "raw.csv").exists())                                   # scratch did not land among the project's files


class TestTheTrashListShowsTheReason(unittest.TestCase):
    """Found by the frontend's live check (2026-12-07): the trash list sent no `extra`, so `extra.reason` never reached the card."""

    def test_only_the_reason_and_the_chat_are_shown(self):
        from api.cleanup import _trash_item
        e = trash.TrashEntry("i1", "u", "scratch", "Scratch files", 10, 1, time.time(), time.time() + 86400, [],
                             {"reason": "expired", "conversation_id": "c1", "conversation": {"id": "c1", "system_prompt": "secret"},
                              "number": 5})
        out = _trash_item(e, time.time())
        self.assertEqual(out.extra, {"reason": "expired", "conversation_id": "c1"})
        self.assertNotIn("secret", out.model_dump_json())
        bare = trash.TrashEntry("i2", "u", "chat_files", "t", 1, 1, time.time(), time.time() + 86400, [], {})
        self.assertEqual(_trash_item(bare, time.time()).extra, {})
