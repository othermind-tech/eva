# tests/test_blocking_io_guard_unit.py
"""
Q-10: slow disk work must not run on the event loop.

EVA serves every request from one event loop. A synchronous directory walk, recursive delete or file copy inside an
`async def` stops every request from every user until it finishes (found live: one model-initiated `search_files` froze the
server for about 30 s). Two kinds of check:

  1. THE GUARD. An AST scan of api/, core/, tools/, utils/ and providers/ lists every blocking call made directly in an
     `async def` body (recursive removes, copies, directory walks and globs, sleeps, sync network and process calls, and the
     one sync helper that copies skill folders). The allow-list is EMPTY: a new blocking call fails this test. The scanner
     has its own tests so the guard cannot go quiet by itself.
  2. THE SITES. Each place that was fixed is run with a deliberately slow disk (a 0.4 s sleep stands in for a big tree) next
     to a ticker task; the longest stall of the loop must stay far below the slow call, and the work must still be done.

Run with:
    pytest tests/test_blocking_io_guard_unit.py -v
"""

from __future__ import annotations

import ast
import asyncio
import os
import pathlib
import shutil
import tempfile
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

BACKEND = pathlib.Path(__file__).resolve().parent.parent
SCANNED = ("api", "core", "tools", "utils", "providers")

# ── 1. the scanner ────────────────────────────────────────────────────────────────────────────────────────────────────────

BLOCKING = {
    "shutil.rmtree", "shutil.copytree", "shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.move",
    "os.walk", "glob.glob", "glob.iglob", "time.sleep", "os.system",
    "subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output",
    "urllib.request.urlopen",
    "requests.get", "requests.post", "requests.put", "requests.delete", "requests.head", "requests.request",
    # sync helpers that do disk work and exist only to be run in a worker thread
    "_sync_skills",                       # core/defaults/sync.py: reads and moves skill folders (ORG-01)
    "skill_folder",                       # core/defaults/pack.py: opens a .skill zip into the cache (ORG-01)
    "read_definitions",                   # core/defaults/seeder.py: lists and reads the bundled YAML files
    "_copy_into_project",                 # api/conversation_management.py: one promoted file
    # the storage report and the clear (H-01): walks and deletes, to be run in a worker thread
    "usage.measure_tree", "usage.project_sectors", "usage.account_sectors", "usage.app_sizes",
    "clear.select", "clear.apply_selection", "clear.clear_scratch", "clear.clear_restore_points",
}
BLOCKING_METHODS = {"rglob", "glob"}      # pathlib.Path.rglob / .glob, on whatever object they are called

# Known blocking calls that are allowed to stay, as (file, function, call). It is empty: every site found has been fixed.
ALLOWED: set = set()


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _own_calls(fn):
    """Calls made directly in an async function's body; not those inside nested functions, lambdas or classes."""
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            yield node
        stack.extend(ast.iter_child_nodes(node))


def scan_source(source: str, label: str = "<src>"):
    found = []
    tree = ast.parse(source)
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)):
        for call in _own_calls(fn):
            name = _dotted(call.func)
            method = call.func.attr if isinstance(call.func, ast.Attribute) else None
            if name in BLOCKING or method in BLOCKING_METHODS:
                found.append((label, fn.name, name or method))
    return found


def scan_tree():
    found = []
    for folder in SCANNED:
        for path in (BACKEND / folder).rglob("*.py"):
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            try:
                found.extend(scan_source(path.read_text(encoding="utf-8"), path.relative_to(BACKEND).as_posix()))
            except SyntaxError:
                continue
    return found


class TestTheGuard(unittest.TestCase):
    def test_no_async_function_blocks_the_event_loop_with_disk_work(self):
        new = sorted(set(scan_tree()) - ALLOWED)
        self.assertEqual(new, [], "a blocking call runs directly inside an `async def` (run it with asyncio.to_thread, "
                                  "or add it to ALLOWED with a reason):\n" + "\n".join(map(str, new)))

    def test_the_allow_list_has_no_stale_entries(self):
        self.assertEqual(sorted(ALLOWED - set(scan_tree())), [], "ALLOWED lists a call that is not there any more")


class TestTheScannerItself(unittest.TestCase):
    def one(self, body):
        return scan_source("import shutil, os, time\nasync def f(p):\n" + "".join("    " + l + "\n" for l in body.splitlines()))

    def test_it_finds_each_kind_of_blocking_call(self):
        for call in ("shutil.rmtree(p)", "shutil.copytree(p, p)", "shutil.copy2(p, p)", "shutil.move(p, p)", "os.walk(p)",
                     "list(p.rglob('*'))", "sorted(p.glob('*.yaml'))", "time.sleep(1)", "subprocess.run(['x'])",
                     "requests.get('u')", "urllib.request.urlopen('u')", "_sync_skills('u', p, {})", "read_definitions(p)",
                     "_copy_into_project(p, p)", "usage.measure_tree(p, b)", "clear.apply_selection(x)", "clear.clear_scratch(x)"):
            self.assertEqual(len(self.one(call)), 1, call)

    def test_a_call_handed_to_a_thread_is_not_a_call_on_the_loop(self):
        self.assertEqual(self.one("await asyncio.to_thread(shutil.rmtree, p)"), [])
        self.assertEqual(self.one("await asyncio.to_thread(os.walk, p)"), [])

    def test_a_nested_function_or_lambda_is_not_the_async_body(self):
        self.assertEqual(self.one("def inner():\n    shutil.rmtree(p)\nawait asyncio.to_thread(inner)"), [])
        self.assertEqual(self.one("await asyncio.to_thread(lambda: shutil.rmtree(p))"), [])

    def test_a_plain_function_is_not_scanned(self):
        self.assertEqual(scan_source("import shutil\ndef f(p):\n    shutil.rmtree(p)\n"), [])

    def test_it_reports_where_the_call_is(self):
        self.assertEqual(self.one("shutil.rmtree(p)"), [("<src>", "f", "shutil.rmtree")])


# ── 2. the sites ──────────────────────────────────────────────────────────────────────────────────────────────────────────

SLOW = 0.4          # the stand-in for a big directory
LIMIT = 0.2         # the loop may not stall longer than this while the slow call runs

_real_rmtree = shutil.rmtree
_real_copy2 = shutil.copy2


def slow_rmtree(path, ignore_errors=False, *a, **k):
    time.sleep(SLOW)
    _real_rmtree(path, ignore_errors)


def slow_copy2(src, dst, *a, **k):
    time.sleep(SLOW)
    return _real_copy2(src, dst)


def slow_listing(*a, **k):
    time.sleep(SLOW)
    return []


async def free_while(coro, tick=0.01):
    """Run `coro` beside a ticker; return (its result, the longest gap between two ticks)."""
    gaps, stop = [], asyncio.Event()

    async def ticker():
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(tick)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0.05)
    try:
        result = await coro
    finally:
        stop.set()
        await task
    return result, max(gaps)


class _Sites(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="eva-q10-")
        self.addCleanup(lambda: _real_rmtree(self.tmp, True))

    def make_tree(self, name="tree"):
        root = pathlib.Path(self.tmp, name)
        (root / "sub").mkdir(parents=True)
        (root / "sub" / "a.txt").write_text("x")
        return root

    def assertFree(self, gap, what):
        self.assertLess(gap, LIMIT, f"{what}: the event loop stalled for {gap:.2f}s while the disk was slow")


class TestFileDeleteTool(_Sites):
    async def test_deleting_a_directory_does_not_block_the_loop(self):
        from tools.default import file_tools
        root = self.make_tree()
        tool = file_tools.DeleteFileTool()
        tool.execution = SimpleNamespace(user_id="u", conversation_id="c", project_workspace=None)
        with patch.object(file_tools, "resolve_path_for_user", return_value=str(root)), \
                patch.object(file_tools.shutil, "rmtree", slow_rmtree):
            result, gap = await free_while(tool.run({"path": str(root), "recursive": True}))
        self.assertEqual(result.result, {"path": str(root), "deleted": "directory_recursive"})
        self.assertFalse(root.exists())
        self.assertFree(gap, "delete_file")


class TestConversationDeletes(_Sites):
    async def _conversation(self):
        from core.db.models import User
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        user_id = f"q10-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
            conv = await DBRepo.create_conversation(db, user_id=user_id, title="q10")
        return user_id, conv.id

    async def test_deleting_one_conversation_does_not_block_the_loop(self):
        from api import conversation_management as cm
        from core.db.session import AsyncSessionLocal
        user_id, conv = await self._conversation()
        root = pathlib.Path(self.tmp, "user")                                     # the standard folder and one under a project
        folders = [root / "conversations" / conv, root / "projects" / "p1" / "conversations" / conv]
        for folder in folders:
            folder.mkdir(parents=True)
            (folder / "report.md").write_text("x", encoding="utf-8")
        with patch("utils.workspace.get_user_root", return_value=root), patch.object(cm.shutil, "rmtree", slow_rmtree):
            async with AsyncSessionLocal() as db:
                result, gap = await free_while(cm.delete_conversation(conv, auth={"user_id": user_id}, db=db))
        self.assertEqual(result["deleted_conversation_id"], conv)
        self.assertEqual([f for f in folders if f.exists()], [])
        self.assertFree(gap, "delete_conversation")

    async def test_deleting_all_conversations_does_not_block_the_loop(self):
        from api import conversation_management as cm
        from core.db.session import AsyncSessionLocal
        user_id, _ = await self._conversation()
        root = pathlib.Path(self.tmp, "user")
        work = root / "conversations"
        (work / "c1").mkdir(parents=True)
        with patch.object(cm, "get_user_root", return_value=root), patch.object(cm.shutil, "rmtree", slow_rmtree):
            async with AsyncSessionLocal() as db:
                result, gap = await free_while(cm.delete_all_conversations(auth={"user_id": user_id}, db=db))
        self.assertEqual(result["deleted_conversations"], 1)
        self.assertFalse(work.exists())
        self.assertFree(gap, "delete_all_conversations")


class TestPromoteFiles(_Sites):
    async def test_copying_files_into_a_project_does_not_block_the_loop(self):
        from api import conversation_management as cm
        src, dst = self.make_tree("conv_ws"), pathlib.Path(self.tmp, "project")
        dst.mkdir()
        (src / "report.md").write_text("hello")
        convo = SimpleNamespace(id="c1", user_id="u1", project_id=None)
        body = SimpleNamespace(project_id="p1", files=["report.md", "sub/a.txt"])
        with patch.object(cm.DBRepoModule.DBRepo, "get_conversation", new=AsyncMock(return_value=convo)), \
                patch("core.db.repository.ProjectRepo.get", new=AsyncMock(return_value=SimpleNamespace(id="p1"))), \
                patch.object(cm, "get_conversation_dir", return_value=src), patch.object(cm, "get_project_dir", return_value=dst), \
                patch.object(cm.shutil, "copy2", slow_copy2):
            result, gap = await free_while(cm.promote_conversation_files("c1", body, auth={"user_id": "u1"}, db=MagicMock()))
        self.assertEqual(result["promoted"], ["report.md", "sub/a.txt"])
        self.assertEqual((dst / "report.md").read_text(), "hello")
        self.assertTrue((dst / "sub" / "a.txt").exists())          # the parent folder is made in the same worker
        self.assertFree(gap, "promote_conversation_files")


class TestSkillDelete(_Sites):
    async def test_deleting_a_skill_folder_does_not_block_the_loop(self):
        from api import skills
        folder = self.make_tree("skill")
        meta = SimpleNamespace(path=folder)
        registry = SimpleNamespace(get_skill=lambda name: meta, remove=lambda name: None)
        with patch.object(skills, "get_skill_registry", return_value=registry), patch.object(skills.shutil, "rmtree", slow_rmtree):
            result, gap = await free_while(skills.delete_skill("s", auth={"user_id": "u"}))
        self.assertEqual(result, {"status": "deleted", "name": "s"})
        self.assertFalse(folder.exists())
        self.assertFree(gap, "delete_skill")


class TestBundledDefaults(_Sites):
    async def test_syncing_the_skills_does_not_block_the_loop(self):
        # ORG-01 (2026-12-08): the sync replaced the seeding; its skill part reads and moves folders, in a worker thread
        from core.defaults import sync
        with patch.object(sync, "_sync_skills", side_effect=lambda *a: time.sleep(SLOW)),                 patch.object(sync, "_sync_agents", new=AsyncMock()), patch.object(sync, "_sync_mcps", new=AsyncMock()):
            _, gap = await free_while(sync.sync_user("u"))
        self.assertFree(gap, "sync_user")

    async def test_reading_the_pack_does_not_block_the_loop(self):
        from core.defaults import pack, sync
        real = pack.current()
        with patch.object(pack, "current", side_effect=lambda: (time.sleep(SLOW), real)[1]),                 patch.object(sync, "_sync_skills"), patch.object(sync, "_sync_agents", new=AsyncMock()),                 patch.object(sync, "_sync_mcps", new=AsyncMock()):
            _, gap = await free_while(sync.sync_user("u"))
        self.assertFree(gap, "pack.current")

    async def test_resetting_a_default_agent_does_not_block_the_loop(self):
        from api import agents
        from core.defaults import seeder
        existing = SimpleNamespace(is_default=True, project_id=None)
        async def reset():
            try:
                await agents.reset_agent("no-such-default", auth={"user_id": "u"})
            except HTTPException as exc:
                return exc.status_code

        with patch.object(agents.subagent_registry, "get", new=AsyncMock(return_value=existing)), \
                patch.object(seeder, "read_definitions", slow_listing):
            status, gap = await free_while(reset())
        self.assertEqual(status, 404)
        self.assertFree(gap, "reset_agent")

    async def test_the_default_definitions_are_still_read_in_name_order_and_unreadable_ones_skipped(self):
        from core.defaults import seeder
        folder = pathlib.Path(self.tmp, "defs")
        folder.mkdir()
        (folder / "b.yaml").write_text("name: beta\ndescription: second\n")
        (folder / "a.yaml").write_text("name: alpha\ndescription: first\n")
        (folder / "c.yaml").write_text("")
        real_glob = pathlib.Path.glob          # the order the file system happens to return must not matter
        with patch.object(pathlib.Path, "glob", lambda self, pattern: reversed(list(real_glob(self, pattern)))):
            names = [data["name"] for _, data in seeder.read_definitions(folder)]
        self.assertEqual(names, ["alpha", "beta"])


if __name__ == "__main__":
    unittest.main()
