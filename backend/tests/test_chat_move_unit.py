"""
Moving a chat into a project puts its files in the project's folder (2026-12-03), where a chat started there writes.

What this covers:

  1. the same for EVA's own folder for the project and a folder of the user's
  2. nothing is overwritten; a repository is never merged; EVA's own files stay with the chat
  3. another drive: copied, compared, and only then removed
  4. a folder that cannot be reached: nothing moves, and the chat is not moved
  5. restore points follow each file, and never point at a file of the project's own
  6. the endpoint, with real rewinds after a move
"""
from __future__ import annotations

import asyncio
import errno
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch

from core.storage import chat_move
from utils import workspace as ws
from tests.restore_support import RestoreEnv


def _uid(prefix="cm"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class Files:
    """Building and reading folders. Mixed into the test cases."""

    def put(self, folder, name, text="x"):
        path = pathlib.Path(folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def names(self, folder):
        folder = pathlib.Path(folder)
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())

    def text(self, folder, name):
        return (pathlib.Path(folder) / name).read_text(encoding="utf-8")


class Case(Files, unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="chatmove_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = patch("utils.workspace.WORKSPACE_ROOT", str(self.tmp / "ws"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = _uid("u")
        self.mine = self.tmp / "my folder"                       # a project folder of the user's
        self.mine.mkdir()

    def flat(self, cid="c"):
        return ws.get_user_root(self.user) / "conversations" / cid

    def project(self, pid):
        return ws.get_user_root(self.user) / "projects" / pid

    def private(self, pid, cid="c"):
        return self.project(pid) / "conversations" / cid

    def move(self, pid, folder=None, cid="c"):
        return ws.move_conversation_workspace_to_project(self.user, cid, pid, None if folder is None else str(folder))

    def kinds(self):
        """(label, project id, folder given to the move, where the files should end up) for both kinds of project folder."""
        return (("EVA's folder", "M", None, self.project("M")), ("my folder", "E", self.mine, self.mine))

    def junction(self, link: pathlib.Path, target: pathlib.Path):
        if os.name != "nt":
            self.skipTest("junctions are Windows only")
        link.parent.mkdir(parents=True, exist_ok=True)
        if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode != 0:
            self.skipTest("a junction could not be created here")


# ---------------------------------------------------------------------------------------------------------------------
# 1. where the files go
# ---------------------------------------------------------------------------------------------------------------------

class TestWhereTheFilesGo(Case):

    def test_into_the_project_folder_whichever_kind_it_is(self):
        for label, pid, folder, target in self.kinds():
            with self.subTest(label):
                cid = _uid("c")
                self.put(self.flat(cid), "report.md", "the report")
                self.put(self.flat(cid), "data/rows.csv", "1,2")
                self.put(self.flat(cid), "conversation.jsonl", "{}")
                out = self.move(pid, folder, cid=cid)
                self.assertEqual(self.text(target, "report.md"), "the report")
                self.assertEqual(self.text(target, "data/rows.csv"), "1,2")
                self.assertFalse((target / "conversation.jsonl").exists())
                self.assertEqual(self.names(self.private(pid, cid)), ["conversation.jsonl"])
                self.assertEqual(self.names(self.flat(cid)), [".project_link"])
                self.assertEqual(ws.get_conversation_dir(self.user, cid), self.private(pid, cid))
                self.assertEqual((out["files_moved"], sorted(out["moved_names"]), out["renamed"], out["left"]),
                                 (2, ["data/", "report.md"], [], []))
                self.assertTrue(_same(out["target"], target))
                self.assertTrue(_same(out["new_path"], self.private(pid, cid)))

    def test_nothing_is_overwritten_and_the_renaming_is_reported(self):
        for label, pid, folder, target in self.kinds():
            with self.subTest(label):
                cid = _uid("c")
                self.put(target, "report.md", "the project's own")
                self.put(target, "report (2).md", "also the project's")
                self.put(target, "out/one.txt", "project one")
                self.put(self.flat(cid), "report.md", "from the chat")
                self.put(self.flat(cid), "out/one.txt", "chat one")
                self.put(self.flat(cid), "out/two.txt", "chat two")
                out = self.move(pid, folder, cid=cid)
                self.assertEqual(self.text(target, "report.md"), "the project's own")
                self.assertEqual(self.text(target, "report (2).md"), "also the project's")
                self.assertEqual(self.text(target, "report (3).md"), "from the chat")
                self.assertEqual(self.text(target, "out/one.txt"), "project one")
                self.assertEqual(self.text(target, "out/one (2).txt"), "chat one")
                self.assertEqual(self.text(target, "out/two.txt"), "chat two")
                self.assertEqual(sorted((r["from"], r["to"]) for r in out["renamed"]),
                                 [("out/one.txt", "out/one (2).txt"), ("report.md", "report (3).md")])
                self.assertEqual(sorted(out["moved_names"]), ["out/one (2).txt", "out/two.txt", "report (3).md"])
                self.assertEqual(out["files_moved"], 3)
                self.assertEqual(sorted(p.name for p in self.flat(cid).iterdir()), [".project_link"])   # the emptied "out" is gone

    def test_a_file_and_a_folder_of_the_same_name_are_both_kept(self):
        self.put(self.mine, "thing/inside.txt", "folder")
        self.put(self.mine, "other", "a file")
        self.put(self.flat(), "thing", "the chat's file")
        self.put(self.flat(), "other/deep.txt", "the chat's folder")
        out = self.move("E", self.mine)
        self.assertEqual(self.text(self.mine, "thing (2)"), "the chat's file")
        self.assertEqual(self.text(self.mine, "other (2)/deep.txt"), "the chat's folder")
        self.assertEqual(self.text(self.mine, "thing/inside.txt"), "folder")
        self.assertEqual(self.text(self.mine, "other"), "a file")
        self.assertIn({"from": "other", "to": "other (2)/"}, out["renamed"])

    def test_a_repository_is_never_mixed_with_anything(self):
        for mark in (".git", ".hg", ".svn"):
            with self.subTest(mark):
                cid, target = _uid("c"), self.tmp / _uid("proj")
                self.put(target, "app/%s/config" % mark, "theirs")
                self.put(target, "app/main.py", "theirs")
                self.put(target, "lib/notes.txt", "plain folder in the project")
                self.put(self.flat(cid), "app/extra.py", "mine")                       # the project's side is the repository
                self.put(self.flat(cid), "lib/%s/config" % mark, "mine")               # the chat's side is the repository
                self.move("E", target, cid=cid)
                self.assertEqual(self.names(target / "app"), sorted([f"{mark}/config", "main.py"]))
                self.assertEqual(self.names(target / "app (2)"), ["extra.py"])
                self.assertEqual(self.names(target / "lib"), ["notes.txt"])
                self.assertEqual(self.names(target / "lib (2)"), [f"{mark}/config"])

    def test_a_repository_or_eva_folder_at_the_top_of_the_chat_stays_with_the_chat(self):
        self.put(self.flat(), ".git/config", "repo")
        self.put(self.flat(), ".eva/state.json", "{}")
        self.put(self.flat(), "report.md")
        out = self.move("E", self.mine)
        self.assertEqual(self.names(self.mine), ["report.md"])
        self.assertEqual(self.names(self.private("E")), [".eva/state.json", ".git/config"])
        self.assertEqual(sorted(l["name"] for l in out["left"]), [".eva", ".git"])
        self.assertTrue(all("kept with the chat" in l["why"] for l in out["left"]))
        self.assertEqual(out["moved_names"], ["report.md"])

    def test_a_repository_inside_a_folder_travels_with_the_folder(self):
        self.put(self.flat(), "tool/.git/config", "repo")
        self.put(self.flat(), "tool/run.py")
        self.move("E", self.mine)
        self.assertEqual(self.names(self.mine), ["tool/.git/config", "tool/run.py"])

    def test_evas_own_folders_in_its_project_folder_are_not_written_into(self):
        for name in ("files", "knowledge", "conversations"):
            self.put(self.flat(), f"{name}/mine.txt", "from the chat")
        out = self.move("M")
        for name in ("files", "knowledge", "conversations"):
            self.assertEqual(self.text(self.project("M"), f"{name} (2)/mine.txt"), "from the chat", name)
            self.assertFalse((self.project("M") / name / "mine.txt").exists(), name)
            self.assertIn({"from": name, "to": f"{name} (2)/"}, out["renamed"])

    def test_in_a_folder_of_the_users_those_names_are_ordinary(self):
        self.put(self.mine, "files/theirs.txt")
        self.put(self.flat(), "files/mine.txt")
        out = self.move("E", self.mine)
        self.assertEqual(self.names(self.mine), ["files/mine.txt", "files/theirs.txt"])
        self.assertEqual(out["renamed"], [])

    def test_the_managed_folder_given_by_path_is_still_treated_as_evas(self):
        self.put(self.flat(), "files/mine.txt")
        self.move("M", self.project("M"))
        self.assertEqual(self.names(self.project("M")), ["files (2)/mine.txt"])

    def test_a_second_move_leaves_merged_files_in_the_first_project_and_takes_the_chats_own(self):
        self.put(self.flat(), "report.md")
        self.put(self.flat(), "conversation.jsonl", "{}")
        self.move("M")
        self.put(self.private("M"), "uploaded-later.txt")                     # in the chat's own folder since the first move
        out = self.move("E", self.mine)
        self.assertTrue((self.project("M") / "report.md").exists())
        self.assertEqual(self.names(self.mine), ["uploaded-later.txt"])
        self.assertEqual(self.names(self.private("E")), ["conversation.jsonl"])
        self.assertFalse(self.private("M").exists())
        self.assertEqual(out["files_moved"], 1)

    def test_deleting_a_moved_chat_keeps_the_files_it_gave_the_project(self):
        self.put(self.flat(), "report.md")
        self.move("M")
        ws.delete_conversation_workspace(self.user, "c")
        self.assertEqual(self.names(self.project("M")), ["report.md"])

    def test_a_project_folder_inside_the_chats_folder_is_left_as_it_is(self):
        inside = self.flat() / "site"
        self.put(inside, "index.html")
        out = self.move("E", inside)
        self.assertEqual(self.names(inside), ["index.html"])
        self.assertEqual(out["files_moved"], 0)
        self.assertEqual(len(out["left"]), 1)
        self.assertEqual(ws.get_conversation_dir(self.user, "c"), self.private("E"))

    def test_a_junction_is_moved_as_a_link_and_what_it_points_at_stays(self):
        outside = self.tmp / "outside"
        self.put(outside, "precious.txt")
        self.junction(self.flat() / "linked", outside)
        self.put(self.mine, "linked/theirs.txt")                              # a real folder of the same name: not merged into
        self.move("E", self.mine)
        self.assertEqual(self.names(outside), ["precious.txt"])
        self.assertEqual(self.names(self.mine / "linked"), ["theirs.txt"])
        self.assertFalse(ws._is_real_dir(self.mine / "linked (2)"))

    def test_a_chats_folder_is_not_poured_through_a_junction_in_the_project(self):
        outside = self.tmp / "outside"
        self.put(outside, "precious.txt")
        self.junction(self.mine / "data", outside)
        self.put(self.flat(), "data/rows.csv")
        self.move("E", self.mine)
        self.assertEqual(self.names(outside), ["precious.txt"])
        self.assertTrue((self.mine / "data (2)" / "rows.csv").exists())

    def test_the_list_of_names_is_capped_but_the_count_is_not(self):
        for i in range(5):
            self.put(self.flat(), f"f{i}.txt")
        with patch.object(chat_move, "MAX_NAMES", 3):
            out = self.move("E", self.mine)
        self.assertEqual((out["files_moved"], len(out["moved_names"])), (5, 3))


# ---------------------------------------------------------------------------------------------------------------------
# 2. another drive, and files that cannot be moved
# ---------------------------------------------------------------------------------------------------------------------

def _other_drive(*_a, **_k):
    raise OSError(errno.EXDEV, "not the same drive")


class TestAnotherDrive(Case):

    def build(self):
        self.put(self.flat(), "report.md", "the report")
        self.put(self.flat(), "data/deep/rows.csv", "1,2")

    def test_the_files_are_copied_and_the_originals_removed(self):
        self.build()
        with patch.object(chat_move.os, "rename", _other_drive):
            out = self.move("E", self.mine)
        self.assertEqual(self.names(self.mine), ["data/deep/rows.csv", "report.md"])
        self.assertEqual(self.text(self.mine, "report.md"), "the report")
        self.assertEqual(self.names(self.flat()), [".project_link"])
        self.assertFalse((self.flat() / "data").exists())
        self.assertEqual((out["files_moved"], out["left"]), (2, []))

    def test_a_copy_that_differs_is_thrown_away_and_the_original_kept(self):
        self.build()
        real_copy = shutil.copy2

        def spoil(source, destination, **kw):
            real_copy(source, destination, **kw)
            if pathlib.Path(source).name == "report.md":
                pathlib.Path(destination).write_text("damaged", encoding="utf-8")

        with patch.object(chat_move.os, "rename", _other_drive), patch.object(chat_move.shutil, "copy2", spoil):
            out = self.move("E", self.mine)
        self.assertEqual(self.text(self.flat(), "report.md"), "the report")
        self.assertEqual(self.names(self.mine), ["data/deep/rows.csv"])          # no damaged copy left behind
        self.assertEqual([l["name"] for l in out["left"]], ["report.md"])
        self.assertEqual((out["files_moved"], out["moved_names"]), (1, ["data/"]))

    def test_a_copy_that_fails_part_way_through_a_folder_loses_nothing(self):
        self.put(self.flat(), "data/a.txt", "a")
        self.put(self.flat(), "data/b.txt", "b")
        real_copy = shutil.copy2

        def full_disk(source, destination, **kw):
            if pathlib.Path(source).name == "b.txt":
                raise OSError(errno.ENOSPC, "no space")
            return real_copy(source, destination, **kw)

        with patch.object(chat_move.os, "rename", _other_drive), patch.object(chat_move.shutil, "copy2", full_disk):
            out = self.move("E", self.mine)
        self.assertEqual(self.names(self.flat() / "data"), ["b.txt"])
        self.assertEqual(self.names(self.mine), ["data/a.txt"])
        self.assertEqual(out["files_moved"], 1)
        self.assertEqual([l["name"] for l in out["left"]], ["data"])

    def test_an_original_that_cannot_be_removed_is_reported(self):
        self.put(self.flat(), "report.md", "the report")
        real_unlink = pathlib.Path.unlink

        def in_use(path, *a, **kw):
            if path.name == "report.md" and _same(path.parent, self.flat()):
                raise PermissionError("in use")
            return real_unlink(path, *a, **kw)

        with patch.object(chat_move.os, "rename", _other_drive), patch.object(pathlib.Path, "unlink", in_use):
            out = self.move("E", self.mine)
        self.assertEqual(self.text(self.flat(), "report.md"), "the report")
        self.assertEqual(self.text(self.mine, "report.md"), "the report")
        self.assertEqual([l["name"] for l in out["left"]], ["report.md"])

    def test_a_link_that_cannot_be_renamed_stays_where_it_is(self):
        outside = self.tmp / "outside"
        self.put(outside, "precious.txt")
        self.junction(self.flat() / "linked", outside)
        with patch.object(chat_move.os, "rename", _other_drive):
            out = self.move("E", self.mine)
        self.assertEqual(self.names(outside), ["precious.txt"])
        self.assertTrue((self.flat() / "linked").exists())
        self.assertFalse((self.mine / "linked").exists())
        self.assertEqual([l["name"] for l in out["left"]], ["linked"])


# ---------------------------------------------------------------------------------------------------------------------
# 3. a folder that cannot be reached
# ---------------------------------------------------------------------------------------------------------------------

class TestReachable(Case):

    def test_what_counts_as_something_to_move(self):
        self.assertFalse(chat_move.has_files_to_move(self.user, "c"))
        self.put(self.flat(), "conversation.jsonl", "{}")
        self.put(self.flat(), ".git/config")
        self.put(self.flat(), ".project_link", "{}")
        (self.flat() / "empty").mkdir()
        self.assertFalse(chat_move.has_files_to_move(self.user, "c"))
        self.put(self.private("A"), "made.txt")                              # in a private folder under a project
        self.assertTrue(chat_move.has_files_to_move(self.user, "c"))

    def test_evas_folder_is_made_but_one_of_the_users_never_is(self):
        chat_move.ensure_reachable(self.user, "M", None)
        self.assertTrue(self.project("M").is_dir())
        missing = self.tmp / "gone drive" / "proj"
        with self.assertRaises(chat_move.FolderNotReachable):
            chat_move.ensure_reachable(self.user, "E", str(missing))
        self.assertFalse(missing.exists())
        chat_move.ensure_reachable(self.user, "E", str(self.mine))
        self.assertEqual(list(self.mine.iterdir()), [])                       # the write test leaves nothing

    def test_a_file_where_the_folder_should_be_is_not_reachable(self):
        path = self.put(self.tmp, "a-file")
        with self.assertRaises(chat_move.FolderNotReachable):
            chat_move.ensure_reachable(self.user, "E", str(path))

    def test_a_folder_that_cannot_be_written_to_is_not_reachable(self):
        with patch.object(chat_move.tempfile, "NamedTemporaryFile", side_effect=PermissionError("read only")):
            with self.assertRaises(chat_move.FolderNotReachable):
                chat_move.ensure_reachable(self.user, "E", str(self.mine))

    def test_a_chat_with_no_files_joins_a_project_whose_folder_is_missing(self):
        self.put(self.flat(), "conversation.jsonl", "{}")
        (self.flat() / "empty").mkdir()
        missing = self.tmp / "gone drive" / "proj"
        out = self.move("E", missing)
        self.assertFalse(missing.exists())
        self.assertFalse((self.tmp / "gone drive").exists())
        self.assertEqual((out["files_moved"], out["left"]), (0, []))
        self.assertEqual(self.names(self.private("E")), ["conversation.jsonl"])


# ---------------------------------------------------------------------------------------------------------------------
# 4. restore points follow the files
# ---------------------------------------------------------------------------------------------------------------------

class TestRepoint(Case):

    def old(self, *parts):
        return str(self.flat().joinpath(*parts))

    def resolve_after_move(self, pid="E", folder="mine"):
        return self.move(pid, self.mine if folder == "mine" else folder)["repoint"]

    def check(self, got, expected):
        self.assertIsNotNone(got)
        self.assertTrue(_same(got, expected), f"{got} != {expected}")

    def test_a_moved_file_a_renamed_file_and_a_file_in_a_moved_folder(self):
        self.put(self.mine, "report.md", "the project's")
        self.put(self.flat(), "report.md")
        self.put(self.flat(), "plain.txt")
        self.put(self.flat(), "data/rows.csv")
        resolve = self.resolve_after_move()
        self.check(resolve(self.old("report.md")), self.mine / "report (2).md")
        self.check(resolve(self.old("plain.txt")), self.mine / "plain.txt")
        self.check(resolve(self.old("data", "rows.csv")), self.mine / "data" / "rows.csv")
        self.check(resolve(self.old("data", "since-deleted.csv")), self.mine / "data" / "since-deleted.csv")

    def test_a_deleted_file_is_never_pointed_at_one_of_the_projects(self):
        self.put(self.mine, "gone.txt", "the project's own")
        self.put(self.mine, "gone (2).txt", "also the project's")
        self.put(self.mine, "out/gone.txt", "the project's own")
        self.put(self.flat(), "out/kept.txt")
        resolve = self.resolve_after_move()
        self.check(resolve(self.old("gone.txt")), self.mine / "gone (3).txt")
        self.check(resolve(self.old("out", "gone.txt")), self.mine / "out" / "gone (2).txt")

    def test_two_deleted_paths_never_share_a_new_place(self):
        self.put(self.mine, "a.txt")
        self.put(self.flat(), "keep.txt")
        resolve = self.resolve_after_move()
        first, second = resolve(self.old("a.txt")), resolve(self.old("a (2).txt"))
        self.assertNotEqual(os.path.normcase(first), os.path.normcase(second))

    def test_the_same_path_always_gets_the_same_answer(self):
        self.put(self.mine, "a.txt")
        self.put(self.flat(), "keep.txt")
        resolve = self.resolve_after_move()
        first = resolve(self.old("a.txt"))
        self.assertEqual(resolve(self.old("a.txt")), first)                   # four tables ask about it

    def test_what_stayed_with_the_chat_follows_it(self):
        self.put(self.flat(), ".git/config")
        self.put(self.flat(), "conversation.jsonl", "{}")
        self.put(self.flat(), "keep.txt")
        resolve = self.resolve_after_move()
        self.check(resolve(self.old(".git", "config")), self.private("E") / ".git" / "config")
        self.check(resolve(self.old(".git", "since-deleted")), self.private("E") / ".git" / "since-deleted")
        self.check(resolve(self.old(".eva", "never-there")), self.private("E") / ".eva" / "never-there")

    def test_a_deleted_file_under_one_of_evas_names(self):
        self.put(self.flat(), "keep.txt")
        resolve = self.resolve_after_move("M", None)
        self.check(resolve(self.old("files", "gone.txt")), self.project("M") / "files (2)" / "gone.txt")

    def test_paths_elsewhere_and_paths_still_there_are_left_alone(self):
        self.put(self.flat(), "report.md")
        self.put(self.mine, "theirs.txt")
        resolve = self.resolve_after_move()
        self.assertIsNone(resolve(str(self.mine / "theirs.txt")))
        self.assertIsNone(resolve(str(self.tmp / "somewhere" / "else.txt")))
        self.assertIsNone(resolve(str(self.flat()) + "-other" + os.sep + "report.md"))
        self.assertIsNone(resolve(self.old(".project_link")))                 # still there

    def test_a_file_that_could_not_be_moved_keeps_its_saved_path(self):
        self.put(self.flat(), "report.md")
        with patch.object(chat_move.os, "rename", _other_drive), patch.object(chat_move.shutil, "copy2", side_effect=OSError("no")):
            resolve = self.resolve_after_move()
        self.assertIsNone(resolve(self.old("report.md")))

    def test_the_store_rewrites_every_table(self):
        from core.restore.store import RestoreStore, path_key
        self.put(self.flat(), "report.md", "version 2")
        store = RestoreStore(self.tmp / "record")
        store.save(1, self.old("report.md"), "file", data=b"version 1")
        resolve = self.resolve_after_move("M", None)
        self.assertGreaterEqual(store.repoint(resolve), 1)
        [row] = store.manifest()
        self.check(row["path"], self.project("M") / "report.md")
        with store._conn(create=False) as conn:
            for table in ("captures", "paths", "baseline", "restore_entries"):
                for saved in conn.execute(f"SELECT path, key FROM {table}").fetchall():
                    self.assertTrue(_same(saved["path"], self.project("M") / "report.md"), (table, saved["path"]))
                    self.assertEqual(saved["key"], path_key(saved["path"]), table)


# ---------------------------------------------------------------------------------------------------------------------
# 5. the endpoint, and real rewinds after a move
# ---------------------------------------------------------------------------------------------------------------------

class TestPromoteAndRewind(Files, RestoreEnv):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        patcher = patch("utils.workspace.WORKSPACE_ROOT", os.path.join(self.root, "ws"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.chat = ws.get_conversation_dir(self.user, self.conv)
        self.mine = pathlib.Path(self.root) / "my folder"
        self.mine.mkdir()
        from core.db.models import Conversation, User
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@test.local", username=self.user, password_hash="x"))
            db.add(Conversation(id=self.conv, user_id=self.user, title="t"))
            await db.commit()

    async def make_project(self, folder):
        from core.db.models import Project
        from core.db.session import AsyncSessionLocal
        pid = _uid("p")
        managed = ws.get_user_root(self.user) / "projects" / pid
        async with AsyncSessionLocal() as db:
            db.add(Project(id=pid, user_id=self.user, name=pid, workspace_path=str(folder or managed)))
            await db.commit()
        return pid, pathlib.Path(folder or managed)

    async def promote(self, pid):
        from api import conversation_management as api
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return await api.promote_conversation_files(self.conv, api.PromoteFilesRequest(project_id=pid),
                                                        auth={"user_id": self.user}, db=db)

    async def project_of_chat(self):
        from core.db.models import Conversation
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return (await db.get(Conversation, self.conv)).project_id

    def in_chat(self):
        return self.execution(project_workspace=str(self.chat))

    async def test_the_answer_says_what_moved_and_what_was_renamed(self):
        from api.conversation_management import PromoteConversationResponse
        pid, target = await self.make_project(self.mine)
        self.put(target, "a.txt", "theirs")
        self.put(self.chat, "a.txt", "mine")
        self.put(self.chat, ".git/config")
        out = PromoteConversationResponse(**await self.promote(pid))
        self.assertEqual((out.workspace_moved, out.files_moved, out.moved), (True, 1, ["a (2).txt"]))
        self.assertEqual(out.renamed, [{"from": "a.txt", "to": "a (2).txt"}])
        self.assertEqual([l["name"] for l in out.left], [".git"])
        self.assertEqual(self.text(target, "a (2).txt"), "mine")
        self.assertEqual(await self.project_of_chat(), pid)

    async def test_a_folder_that_cannot_be_reached_changes_nothing(self):
        from fastapi import HTTPException
        pid, target = await self.make_project(pathlib.Path(self.root) / "gone drive" / "proj")
        self.put(self.chat, "report.md", "the report")
        with self.assertRaises(HTTPException) as ctx:
            await self.promote(pid)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("the chat was not moved", ctx.exception.detail)
        self.assertIsNone(await self.project_of_chat())
        self.assertEqual(self.names(self.chat), ["report.md"])
        self.assertFalse(target.exists())
        self.assertEqual(ws.get_conversation_dir(self.user, self.conv), self.chat)       # no redirect was left

    async def test_with_no_files_an_unreachable_folder_does_not_stop_the_move(self):
        pid, target = await self.make_project(pathlib.Path(self.root) / "gone drive" / "proj")
        out = await self.promote(pid)
        self.assertEqual((out["workspace_moved"], out["files_moved"]), (True, 0))
        self.assertEqual(await self.project_of_chat(), pid)
        self.assertFalse(target.exists())

    async def rewind_after_move(self, folder):
        """One turn changes a file and creates one; the project has files of the same names; move; rewind."""
        self.put(self.chat, "a.txt", "before")
        pid, target = await self.make_project(folder)
        self.put(target, "a.txt", "the project's a")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "after"}, execution=self.in_chat())
        await self.call("write_file", {"path": "sub/new.txt", "content": "made by the turn"}, execution=self.in_chat())
        await self.promote(pid)
        self.assertEqual(self.text(target, "a (2).txt"), "after")
        await self.restore(seq)
        self.assertEqual(self.text(target, "a (2).txt"), "before")                      # the chat's file went back
        self.assertEqual(self.text(target, "a.txt"), "the project's a")                  # the project's was not touched
        self.assertFalse((target / "sub" / "new.txt").exists())
        self.assertFalse((self.chat / "a.txt").exists())                                # nothing written back to the old place

    async def test_rewind_after_a_move_into_evas_project_folder(self):
        await self.rewind_after_move(None)

    async def test_rewind_after_a_move_into_a_folder_of_the_users(self):
        await self.rewind_after_move(self.mine)

    async def test_a_file_edited_by_hand_after_the_move_is_still_a_conflict(self):
        pid, target = await self.make_project(self.mine)
        self.put(self.chat, "a.txt", "before")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "after"}, execution=self.in_chat())
        await self.promote(pid)
        self.assertEqual(self.preview(seq)["conflicts"], [])                            # what EVA last wrote is known at the new place
        self.put(target, "a.txt", "rewritten by the user, longer")
        conflicts = self.preview(seq)["conflicts"]
        self.assertEqual([os.path.basename(c) for c in conflicts], ["a.txt"])

    async def test_rewind_after_two_moves(self):
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "keep.txt", "content": "x"}, execution=self.in_chat())
        self.put(self.chat, ".eva/n.txt", "one")                                        # stays with the chat on every move
        first, first_folder = await self.make_project(None)
        second, second_folder = await self.make_project(self.mine)
        await self.promote(first)
        await self.promote(second)
        await self.restore(seq)
        self.assertFalse((first_folder / "keep.txt").exists())       # it is in the first project (where it stayed) and rewinds there
        self.assertEqual(self.names(second_folder), [])

    async def test_a_file_deleted_before_the_move_never_costs_the_project_its_own(self):
        pid, target = await self.make_project(self.mine)
        self.put(target, "notes.txt", "the project's notes")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "notes.txt", "content": "made by the turn"}, execution=self.in_chat())
        os.remove(self.chat / "notes.txt")                                              # gone before the move
        await self.promote(pid)
        await self.restore(seq)
        self.assertEqual(self.text(target, "notes.txt"), "the project's notes")


if __name__ == "__main__":
    unittest.main()
