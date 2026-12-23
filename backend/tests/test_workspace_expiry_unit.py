"""
The expiry of conversation working folders, and moving a chat's files between projects (2026-12-03).

Found as two bugs: the daily cleanup deleted the folder of a chat that had been moved into a project (it judged the age of the marker left
behind), and a second move left the files under the first project. What this covers:

  1. a move takes the files from wherever they are, and overwrites nothing
  2. age is the chat's last activity or the newest file, whichever is later
  3. a chat (or daemon) that belongs to a project is never expired
  4. what expires goes to the trash and can be put back; nothing with a file in it is removed for good
  5. deleting a chat finds every folder it has
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from core.storage import expiry, trash
from utils import workspace as ws

DAY = 86400


def _uid(prefix="wx"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Case(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="expiry_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for target, value in (("utils.workspace.WORKSPACE_ROOT", str(self.tmp / "ws")), ("config.settings.WORKSPACE_ROOT", str(self.tmp / "ws")),
                              ("config.settings.TRASH_DIR", str(self.tmp / "trash")), ("config.settings.WORKSPACE_TTL_DAYS", 90),
                              ("config.settings.CLEANUP_TRASH_MAX_ITEM_MB", 100), ("config.settings.CLEANUP_TRASH_MAX_TOTAL_MB", 200)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = _uid("u")

    # -- building ----------------------------------------------------------
    def put(self, folder: pathlib.Path, name: str, days_old: float = 0, text: str = "x") -> pathlib.Path:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        when = time.time() - days_old * DAY
        os.utime(path, (when, when))
        return path

    def flat(self, cid):
        return ws.get_user_root(self.user) / "conversations" / cid

    def in_project(self, pid, cid):
        return ws.get_user_root(self.user) / "projects" / pid / "conversations" / cid

    def names(self, folder):
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())

    def entries(self):
        return trash.list_entries(self.user)

    def fact(self, *, days_ago=None, in_project=False, title="My chat"):
        return expiry.Fact(title, 0.0 if days_ago is None else time.time() - days_ago * DAY, in_project)

    def expire(self, facts=None):
        return expiry.expire_user(self.user, 90, facts or {})


# ---------------------------------------------------------------------------------------------------------------------
# 1. moving
# ---------------------------------------------------------------------------------------------------------------------

class TestMoving(Case):
    """Which folders a move takes files from. Where they go and how names clash is in test_chat_move_unit.py."""

    def move(self, cid, pid):
        return ws.move_conversation_workspace_to_project(self.user, cid, pid)

    def project(self, pid):
        return ws.get_user_root(self.user) / "projects" / pid

    def test_a_second_move_leaves_the_first_projects_files_where_they_are(self):
        self.put(self.flat("c"), "report.md")
        self.put(self.flat("c"), "data/rows.csv")
        self.move("c", "A")
        second = self.move("c", "B")
        self.assertEqual(self.names(self.project("A")), ["data/rows.csv", "report.md"])
        self.assertEqual(second["files_moved"], 0)
        self.assertFalse(self.in_project("A", "c").exists())
        self.assertEqual(ws.get_conversation_dir(self.user, "c"), self.in_project("B", "c"))
        self.assertEqual(self.names(self.flat("c")), [".project_link"])

    def test_files_left_behind_by_an_earlier_move_are_collected(self):
        self.put(self.in_project("A", "c"), "stranded.txt")                       # what the old second move left
        self.put(self.in_project("B", "c"), "newer.txt")
        self.put(self.flat("c"), ".project_link", text='{"project_id": "B"}')
        self.move("c", "C")
        self.assertEqual(self.names(self.project("C")), ["newer.txt", "stranded.txt"])
        for old in ("A", "B"):
            self.assertFalse(self.in_project(old, "c").exists(), old)

    def test_the_folder_the_chat_is_in_now_keeps_its_names(self):
        self.put(self.in_project("A", "c"), "report.md", text="current")
        self.put(self.in_project("A", "c"), "out/one.txt", text="one")
        self.put(self.in_project("Z", "c"), "report.md", text="from Z")             # left by an earlier move
        self.put(self.in_project("Z", "c"), "out/two.txt", text="two")
        self.put(self.flat("c"), "report.md", text="from the standard folder")
        self.put(self.flat("c"), "out/one.txt", text="another one")
        self.put(self.flat("c"), ".project_link", text='{"project_id": "A"}')
        self.move("c", "B")
        target = self.project("B")
        self.assertEqual(self.names(target), ["out/one (2).txt", "out/one.txt", "out/two.txt", "report (2).md", "report (3).md", "report.md"])
        self.assertEqual((target / "report.md").read_text(), "current")
        self.assertEqual({(target / n).read_text() for n in ("report (2).md", "report (3).md")}, {"from Z", "from the standard folder"})
        self.assertEqual((target / "out/one.txt").read_text(), "one")
        self.assertEqual((target / "out/one (2).txt").read_text(), "another one")

    def test_a_chat_that_started_inside_a_project_brings_what_is_in_its_own_folder(self):
        self.put(self.in_project("A", "c"), "made-there.txt")                       # no redirect stub: it was never moved
        self.move("c", "B")
        self.assertEqual(self.names(self.project("B")), ["made-there.txt"])

    def test_moving_to_where_it_already_is_changes_nothing(self):
        self.put(self.flat("c"), "report.md", text="the report")
        self.move("c", "A")
        again = self.move("c", "A")
        self.assertEqual(again["files_moved"], 0)
        self.assertEqual(self.names(self.project("A")), ["report.md"])

    def test_a_chat_with_no_folder_yet_gets_the_project_folder_and_the_redirect(self):
        result = self.move("c", "A")
        self.assertEqual(result["files_moved"], 0)
        self.assertEqual(ws.get_conversation_dir(self.user, "c"), self.in_project("A", "c"))

    def junction(self, link: pathlib.Path, target: pathlib.Path):
        if os.name != "nt":
            self.skipTest("junctions are Windows only")
        link.parent.mkdir(parents=True, exist_ok=True)
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if made.returncode != 0:
            self.skipTest("a junction could not be created here")

    def test_a_chat_folder_that_is_a_junction_under_a_project_is_not_emptied(self):
        outside = self.tmp / "outside"
        self.put(outside, "precious.txt")
        self.junction(self.in_project("A", "c"), outside)
        self.put(self.flat("c"), "report.md")
        self.move("c", "B")
        self.assertEqual(self.names(outside), ["precious.txt"])
        self.assertTrue((self.project("B") / "report.md").exists())
        ws.delete_conversation_workspace(self.user, "c")
        self.assertEqual(self.names(outside), ["precious.txt"])

    def test_another_chats_folder_is_not_touched(self):
        self.put(self.in_project("A", "other"), "keep.txt")
        self.put(self.flat("c"), "report.md")
        self.move("c", "B")
        self.assertEqual(self.names(self.in_project("A", "other")), ["keep.txt"])


# ---------------------------------------------------------------------------------------------------------------------
# 2. age is the last activity
# ---------------------------------------------------------------------------------------------------------------------

class TestAge(Case):

    def stale(self, **kw):
        return sorted(ws.find_stale_conversation_dirs(self.user, 90, **kw))

    def test_the_later_of_the_newest_file_and_the_last_message_counts(self):
        for cid in ("quiet", "chatting", "writing"):
            self.put(self.flat(cid), "old.txt", days_old=200)
        self.put(self.flat("writing"), "new.txt", days_old=1)
        activity = {"quiet": time.time() - 100 * DAY, "chatting": time.time() - 2 * DAY, "writing": time.time() - 100 * DAY}
        self.assertEqual(self.stale(activity=activity), ["quiet"])                  # a new file counts though the last message is old
        self.assertEqual(self.stale(), ["chatting", "quiet"])                       # with nothing known, the files decide

    def test_just_inside_the_time_is_kept(self):
        self.put(self.flat("c"), "old.txt", days_old=200)
        self.assertEqual(self.stale(activity={"c": time.time() - 89 * DAY}), [])
        self.assertEqual(self.stale(activity={"c": time.time() - 91 * DAY}), ["c"])

    def test_a_chat_in_use_is_not_expired(self):
        self.put(self.flat("c"), "old.txt", days_old=200)
        out = self.expire({"c": self.fact(days_ago=1)})
        self.assertEqual(out["dirs_deleted"], 0)
        self.assertTrue(self.flat("c").exists())


# ---------------------------------------------------------------------------------------------------------------------
# 3. projects are never expired
# ---------------------------------------------------------------------------------------------------------------------

class TestProjects(Case):

    def test_a_moved_chat_keeps_everything_however_old(self):
        self.put(self.flat("c"), "report.md")
        ws.move_conversation_workspace_to_project(self.user, "c", "A")
        link = self.flat("c") / ".project_link"
        when = time.time() - 400 * DAY
        os.utime(link, (when, when))
        self.put(self.in_project("A", "c"), "report.md", days_old=400)
        out = self.expire({})                                                      # even with nothing known about it
        self.assertEqual(out["dirs_deleted"], 0)
        self.assertEqual(self.names(self.in_project("A", "c")), ["report.md"])
        self.assertTrue(link.exists())
        self.assertEqual(self.entries(), [])

    def test_a_chat_that_belongs_to_a_project_is_kept_even_without_a_redirect(self):
        self.put(self.flat("c"), "upload.txt", days_old=400)
        out = self.expire({"c": self.fact(days_ago=400, in_project=True)})
        self.assertEqual(out["dirs_deleted"], 0)
        self.assertTrue(self.flat("c").exists())


# ---------------------------------------------------------------------------------------------------------------------
# 4. into the trash
# ---------------------------------------------------------------------------------------------------------------------

class TestTheTrash(Case):

    def test_an_expired_folder_goes_to_the_trash_under_the_chats_name(self):
        self.put(self.flat("c"), "report.md", days_old=200, text="the report")
        out = self.expire({"c": self.fact(days_ago=100, title="Quarterly numbers")})
        self.assertEqual((out["dirs_deleted"], out["dirs_kept"]), (1, 0))
        self.assertEqual(out["bytes_freed"], len("the report"))
        self.assertFalse(self.flat("c").exists())
        [entry] = self.entries()
        self.assertEqual((entry.kind, entry.title, entry.files), (expiry.TRASH_KIND, "Quarterly numbers", 1))
        self.assertEqual(entry.extra, {"conversation_id": "c", "reason": "expired"})
        self.assertGreater(entry.expires_at, time.time() + 6 * DAY)
        self.assertEqual([r["note"] for r in trash.read_log(self.user)], ["expired"])

    def test_a_folder_nobody_claims_is_trashed_by_its_files(self):
        self.put(self.flat("gone"), "leftover.txt", days_old=200)
        self.expire({})
        [entry] = self.entries()
        self.assertEqual(entry.title, "Files of a deleted chat")

    def test_a_folder_with_no_file_is_simply_removed(self):
        folder = self.flat("empty")
        (folder / "sub").mkdir(parents=True)
        when = time.time() - 200 * DAY
        os.utime(folder, (when, when))
        out = self.expire({})
        self.assertEqual(out["dirs_deleted"], 1)
        self.assertFalse(folder.exists())
        self.assertEqual(self.entries(), [])

    def test_what_is_too_large_for_the_trash_stays_where_it_is(self):
        for label, item_mb, total_mb in (("too large an item", 0, 200), ("no room left", 100, 0)):
            with self.subTest(label), patch("config.settings.CLEANUP_TRASH_MAX_ITEM_MB", item_mb), \
                    patch("config.settings.CLEANUP_TRASH_MAX_TOTAL_MB", total_mb):
                self.put(self.flat("big"), "big.bin", days_old=200, text="0123456789")
                out = self.expire({})
                self.assertEqual((out["dirs_deleted"], out["dirs_kept"], out["bytes_freed"]), (0, 1, 0))
                self.assertEqual(self.names(self.flat("big")), ["big.bin"])
                self.assertEqual(self.entries(), [])

    def test_a_move_that_fails_removes_nothing(self):
        self.put(self.flat("c"), "report.md", days_old=200)
        with patch("core.storage.trash.shutil.move", side_effect=PermissionError("in use")):
            out = self.expire({})
        self.assertEqual((out["dirs_deleted"], out["dirs_kept"]), (0, 1))
        self.assertEqual(self.names(self.flat("c")), ["report.md"])

    def test_a_chat_with_a_run_in_progress_is_left_alone(self):
        self.put(self.flat("c"), "report.md", days_old=200)
        with patch("core.storage.cleaner.is_busy", return_value=True):
            out = self.expire({})
        self.assertEqual(out["dirs_deleted"], 0)
        self.assertTrue(self.flat("c").exists())

    async def restore(self, entry_id):
        from core.storage import cleaner_run
        roots = cleaner_run.Roots.from_settings()
        return await cleaner_run.restore_item(self.user, entry_id, roots)

    async def test_expired_files_can_be_put_back_even_after_the_chat_made_an_empty_folder_again(self):
        self.put(self.flat("c"), "report.md", days_old=200, text="the report")
        self.expire({})
        [entry] = self.entries()
        ws.get_conversation_dir(self.user, "c")                                    # the chat was opened again
        self.assertTrue(self.flat("c").is_dir())
        await self.restore(entry.id)
        self.assertEqual((self.flat("c") / "report.md").read_text(), "the report")
        self.assertEqual(self.entries(), [])

    async def test_new_files_in_the_way_are_never_overwritten(self):
        self.put(self.flat("c"), "report.md", days_old=200, text="the old report")
        self.expire({})
        [entry] = self.entries()
        self.put(self.flat("c"), "report.md", text="a new report")
        with self.assertRaises(trash.Conflict):
            await self.restore(entry.id)
        self.assertEqual((self.flat("c") / "report.md").read_text(), "a new report")
        self.assertEqual([e.id for e in self.entries()], [entry.id])


class TestThePass(Case):

    async def test_the_pass_reads_the_database_and_applies_the_rules(self):
        from core.db.models import Conversation, DaemonConfig, User
        from core.db.session import AsyncSessionLocal
        from core.tasks.cleanup import _expire_workspaces
        long_ago = datetime.now(timezone.utc) - timedelta(days=200)
        recent = datetime.now(timezone.utc) - timedelta(days=1)
        ids = {name: _uid(name) for name in ("quiet", "active", "projected", "daemon", "idled", "projdaemon")}
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@test.local", username=self.user, password_hash="x"))
            for name, updated, project in (("quiet", long_ago, None), ("active", recent, None), ("projected", long_ago, "p1")):
                db.add(Conversation(id=ids[name], user_id=self.user, title=f"chat {name}", project_id=project,
                                    created_at=long_ago, updated_at=updated))
            for name, last, project in (("daemon", recent, None), ("idled", long_ago, None), ("projdaemon", long_ago, "p1")):
                db.add(DaemonConfig(id=ids[name], user_id=self.user, name=f"d-{name}",
                                    project_id=project, last_run_at=last))
            await db.commit()
        for cid in ids.values():
            self.put(self.flat(cid), "old.txt", days_old=200)
        await _expire_workspaces()
        left = {name for name, cid in ids.items() if self.flat(cid).exists()}
        self.assertEqual(left, {"active", "projected", "daemon", "projdaemon"})
        self.assertEqual(sorted(e.title for e in self.entries()), ["Daemon d-idled", "chat quiet"])

    async def test_when_the_database_cannot_be_read_nothing_is_removed(self):
        from core.tasks.cleanup import _expire_workspaces
        self.put(self.flat("c"), "report.md", days_old=200)
        with patch("core.storage.expiry.load_facts", new=AsyncMock(side_effect=RuntimeError("no database"))):
            with self.assertRaises(RuntimeError):
                await _expire_workspaces()
        self.assertEqual(self.names(self.flat("c")), ["report.md"])

    def test_a_stored_time_without_a_zone_is_read_as_utc(self):
        naive = datetime(2026, 1, 1, 12, 0, 0)
        self.assertEqual(expiry._epoch(naive), naive.replace(tzinfo=timezone.utc).timestamp())
        self.assertEqual(expiry._epoch(None), 0.0)

    async def test_the_daily_loop_runs_this_pass(self):
        from core.tasks import cleanup
        ran = []

        async def one_pass(name, fn):
            ran.append((name, fn))

        with patch.object(cleanup, "_run_pass_with_retry", new=one_pass), \
                patch.object(cleanup.asyncio, "sleep", new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await cleanup.workspace_cleanup_loop()
        self.assertEqual(ran[0], ("Workspace cleanup", cleanup._expire_workspaces))


# ---------------------------------------------------------------------------------------------------------------------
# 5. deleting a chat
# ---------------------------------------------------------------------------------------------------------------------

class TestDeleting(Case):

    def test_every_folder_the_chat_has_is_removed_and_no_one_elses(self):
        self.put(self.in_project("A", "c"), "stranded.txt", text="aaaa")
        self.put(self.in_project("B", "c"), "current.txt", text="bb")
        self.put(self.flat("c"), ".project_link", text='{"project_id": "B"}')
        self.put(self.in_project("A", "other"), "keep.txt")
        freed = ws.delete_conversation_workspace(self.user, "c")
        self.assertEqual(freed, 6)
        for gone in (self.in_project("A", "c"), self.in_project("B", "c"), self.flat("c")):
            self.assertFalse(gone.exists(), gone)
        self.assertEqual(self.names(self.in_project("A", "other")), ["keep.txt"])

    async def test_the_delete_call_removes_every_folder_of_the_chat(self):
        """The endpoint itself: it had its own removal code that took only the folder the chat pointed at."""
        from api import conversation_management as api
        from core.db.models import Conversation, User
        from core.db.session import AsyncSessionLocal
        moved, started_there, other = _uid("moved"), _uid("there"), _uid("other")
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@test.local", username=self.user, password_hash="x"))
            for cid, project in ((moved, "B"), (started_there, "A"), (other, "A")):
                db.add(Conversation(id=cid, user_id=self.user, title="t", project_id=project))
            await db.commit()
        self.put(self.in_project("A", moved), "stranded.txt")
        self.put(self.in_project("B", moved), "current.txt")
        self.put(self.flat(moved), ".project_link", text='{"project_id": "B"}')
        self.put(self.in_project("A", started_there), "made-there.txt")             # started in a project: no redirect
        self.put(self.in_project("A", other), "keep.txt")
        for cid in (moved, started_there):
            async with AsyncSessionLocal() as db:
                await api.delete_conversation(cid, None, auth={"user_id": self.user}, db=db)
        for gone in (self.in_project("A", moved), self.in_project("B", moved), self.flat(moved), self.in_project("A", started_there),
                     self.flat(started_there)):
            self.assertFalse(gone.exists(), gone)
        self.assertEqual(self.names(self.in_project("A", other)), ["keep.txt"])

    def test_an_odd_id_widens_nothing(self):
        self.put(self.flat("c"), "keep.txt")
        for odd in ("", ".", "..", "../c", "a/b"):
            self.assertEqual(ws.delete_conversation_workspace(self.user, odd), 0, repr(odd))
        self.assertEqual(self.names(self.flat("c")), ["keep.txt"])


if __name__ == "__main__":
    unittest.main()
