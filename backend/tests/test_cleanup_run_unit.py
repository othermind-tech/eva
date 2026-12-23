"""
P-21: the cleaner's run, the trash and the purge, end to end on temporary folders and the test database.

  1. a run works the selection out again and acts only on what is still there; trash or delete at once as the rules say
     (what rebuilds itself, anything large, and what would not fit in the trash go at once)
  2. each kind does its own thing: folders, library entries, search-index entries, chats (rows and folders, with a rollback),
     working files, restore points, compacting the database
  3. a chat that went to the trash comes back with its row; a restore never overwrites
  4. the purge removes what expired, tells the user when it starts and ends, and the endpoints behave
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import shutil
import sqlite3
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from core.storage import cleaner, cleaner_run, trash
from core.storage.cleaner import Roots

DAY = 86400
MB = 1024 * 1024


def put(path: pathlib.Path, size: int = 100, age_days: float = 100) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    t = time.time() - age_days * DAY
    os.utime(path, (t, t))
    return path


async def make_user():
    from core.db.models import User
    from core.db.session import AsyncSessionLocal
    u = str(uuid.uuid4())
    async with AsyncSessionLocal() as db:
        db.add(User(id=u, email=f"{u}@test.local", username=u, password_hash="x"))
        await db.commit()
    return u


async def make_chat(user, title="A chat", project_id=None, age_days=30):
    from core.db.models import Conversation
    from core.db.session import AsyncSessionLocal
    cid = str(uuid.uuid4())
    t = datetime.now(timezone.utc) - timedelta(days=age_days)
    async with AsyncSessionLocal() as db:
        db.add(Conversation(id=cid, user_id=user, title=title, project_id=project_id, created_at=t, updated_at=t))
        await db.commit()
    return cid


async def chat_exists(cid):
    from core.db.models import Conversation
    from core.db.session import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        return await db.get(Conversation, cid) is not None


class Base(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-run-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws, self.tr, self.dbdir, self.trash_dir = self.tmp / "ws", self.tmp / "tr", self.tmp / "db", self.tmp / "trash"
        for p in (self.ws, self.tr, self.dbdir):
            p.mkdir()
        self.roots = Roots(self.ws, self.tr, self.dbdir, self.dbdir / "eva.db")
        for target, value in (("config.settings.TRASH_DIR", str(self.trash_dir)),):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.user = await make_user()

    async def run_rows(self, selections, **kw):
        return await cleaner_run.run(self.user, selections, roots=self.roots, **kw)

    def leftover(self, size=100, age=100):
        cid = str(uuid.uuid4())
        return put(self.ws / self.user / "conversations" / cid / "a.txt", size, age).parent


class TestPathKinds(Base):

    async def test_a_leftover_goes_to_the_trash_and_can_be_seen_there(self):
        d = self.leftover(300)
        rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})
        self.assertEqual([(r.outcome, r.bytes) for r in rep.results], [("trashed", 300)])
        self.assertFalse(d.exists())
        (entry,) = trash.list_entries(self.user)
        self.assertEqual((entry.kind, entry.bytes, entry.title), (cleaner.CONVERSATION_LEFTOVERS, 300, "Leftover of a deleted chat"))
        self.assertEqual(trash.read_log(self.user)[0]["action"], "trashed")

    async def test_a_large_item_is_deleted_at_once_and_never_trashed(self):
        d = self.leftover(2 * MB)
        with patch("config.settings.CLEANUP_TRASH_MAX_ITEM_MB", 1):
            rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})
        self.assertEqual([(r.outcome, r.bytes) for r in rep.results], [("deleted", 2 * MB)])
        self.assertFalse(d.exists())
        self.assertEqual(trash.list_entries(self.user), [])

    async def test_what_rebuilds_itself_is_deleted_at_once(self):
        f = put(self.dbdir / "eva.db.bak_1", 50, 100)
        rep = await self.run_rows({cleaner.TEMP_LEFTOVERS: None})
        self.assertEqual([r.outcome for r in rep.results], ["deleted"])
        self.assertFalse(f.exists())
        self.assertEqual(trash.list_entries(self.user), [])

    async def test_what_would_not_fit_in_the_trash_is_deleted_at_once_and_says_why(self):
        a, b = self.leftover(600 * 1024), self.leftover(600 * 1024)
        with patch("config.settings.CLEANUP_TRASH_MAX_TOTAL_MB", 1):                  # room for one of the two
            rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})
        outcomes = sorted((r.outcome, r.reason) for r in rep.results)
        self.assertEqual(outcomes, [("deleted", "trash_full"), ("trashed", "")])
        self.assertEqual(len(trash.list_entries(self.user)), 1)
        self.assertFalse(a.exists() or b.exists())
        self.assertIn("trash was full", [r for r in rep.results if r.reason][0].message)

    async def test_only_the_chosen_items_of_a_row_are_touched(self):
        a, b = self.leftover(), self.leftover()
        findings, _ = await cleaner.scan(self.user, roots=self.roots, kinds=[cleaner.CONVERSATION_LEFTOVERS])
        wanted = [i.id for i in findings[0].items if i.path == a]
        rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: wanted})
        self.assertEqual(len(rep.results), 1)
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())

    async def test_an_empty_choice_does_nothing(self):
        d = self.leftover()
        rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: []})
        self.assertEqual(rep.results, [])
        self.assertTrue(d.exists())

    async def test_an_item_that_is_no_longer_there_is_reported_as_gone(self):
        rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: ["0123456789abcdef"]})
        self.assertEqual([(r.outcome, r.reason) for r in rep.results], [("skipped", "gone")])

    async def test_another_users_folders_are_not_touched(self):
        other = await make_user()
        theirs = put(self.ws / other / "conversations" / str(uuid.uuid4()) / "a.txt").parent
        self.leftover()
        await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})
        self.assertTrue(theirs.exists())

    async def test_something_changed_in_the_last_hour_is_left_alone(self):
        d = self.leftover(age=0.0001)
        rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})
        self.assertEqual(rep.results, [])                                              # the scan did not even offer it
        self.assertTrue(d.exists())

    async def test_a_change_between_the_scan_and_the_action_is_caught(self):
        d = self.leftover()
        state = cleaner_run._State(self.user, self.roots, time.time(), 3600, 0, 10 * MB, 100)
        item = cleaner.Item(d, 100, 1, time.time() - 100 * DAY, "x")
        put(d / "late.txt", 5, age_days=0)
        res = await cleaner_run._apply_path(state, cleaner.Finding(cleaner.CONVERSATION_LEFTOVERS, "orphans", "t", "d", cleaner.SAFE), item)
        self.assertEqual((res.outcome, res.reason), ("skipped", "changed_recently"))
        self.assertTrue(d.exists())

    async def test_a_path_outside_eva_roots_is_never_touched(self):
        outside = put(self.tmp / "elsewhere" / "precious.txt").parent
        state = cleaner_run._State(self.user, self.roots, time.time(), 3600, 0, 10 * MB, 100)
        item = cleaner.Item(outside, 100, 1, 0.0, "x")
        res = await cleaner_run._apply_path(state, cleaner.Finding(cleaner.CONVERSATION_LEFTOVERS, "orphans", "t", "d", cleaner.SAFE), item)
        self.assertEqual((res.outcome, res.reason), ("skipped", "outside"))
        self.assertTrue(outside.exists())

    async def test_one_item_failing_does_not_stop_the_others(self):
        a, b = self.leftover(), self.leftover()
        real = trash.add
        n = {"c": 0}

        def flaky(*args, **kw):
            n["c"] += 1
            if n["c"] == 1:
                raise trash.TrashError("move_failed", "no")
            return real(*args, **kw)
        with patch("core.storage.cleaner_run.trash.add", side_effect=flaky):
            rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})
        self.assertEqual(sorted(r.outcome for r in rep.results), ["failed", "trashed"])
        self.assertEqual(sum(1 for p in (a, b) if p.exists()), 1)
        self.assertIn("could not be moved", [r for r in rep.results if r.outcome == "failed"][0].message)

    async def test_a_second_run_at_the_same_time_is_refused(self):
        self.leftover()
        gate = asyncio.Event()
        real = cleaner_run._apply

        async def slow(*a, **k):
            await gate.wait()
            return await real(*a, **k)
        with patch("core.storage.cleaner_run._apply", side_effect=slow):
            first = asyncio.create_task(self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None}))
            await asyncio.sleep(0.2)
            with self.assertRaises(cleaner_run.AlreadyRunning):
                await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})
            gate.set()
            await first
        await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None})                  # and a later one is fine

    async def test_the_report_adds_up(self):
        self.leftover(10)
        put(self.dbdir / "eva.db.bak_1", 20, 100)
        rep = await self.run_rows({cleaner.CONVERSATION_LEFTOVERS: None, cleaner.TEMP_LEFTOVERS: None})
        self.assertEqual((rep.count("trashed"), rep.count("deleted"), rep.bytes_of("trashed"), rep.bytes_of("deleted")), (1, 1, 10, 20))


class TestOtherKinds(Base):

    async def test_search_index_entries_of_a_removed_document_are_deleted(self):
        calls = []
        with patch.object(cleaner, "load_vector_groups", return_value=[cleaner.VecGroup(None, "gone.pdf", 4, 400)]), \
             patch.object(cleaner, "delete_vector_group", side_effect=lambda u, p, f: calls.append((u, p, f)) or 4):
            rep = await self.run_rows({cleaner.INDEX_LEFTOVERS: None})
        self.assertEqual(calls, [(self.user, None, "gone.pdf")])
        self.assertEqual([(r.outcome, r.bytes) for r in rep.results], [("deleted", 400)])

    async def test_a_library_entry_without_its_file_is_removed(self):
        from core.db.models import Attachment
        from core.db.session import AsyncSessionLocal
        aid = str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            db.add(Attachment(id=aid, user_id=self.user, attachment_type="file", filename="lost.pdf", blob_path="lost.pdf",
                              created_at=datetime.now(timezone.utc) - timedelta(days=30)))
            await db.commit()
        rep = await self.run_rows({cleaner.LIBRARY_MISSING: None})
        self.assertEqual([r.outcome for r in rep.results], ["deleted"])
        async with AsyncSessionLocal() as db:
            self.assertIsNone(await db.get(Attachment, aid))

    async def test_a_library_entry_a_chat_uses_is_not_removed(self):
        from core.db.models import Attachment, ConversationAttachment
        from core.db.session import AsyncSessionLocal
        aid, cid = str(uuid.uuid4()), await make_chat(self.user)
        async with AsyncSessionLocal() as db:
            db.add(Attachment(id=aid, user_id=self.user, attachment_type="file", filename="lost.pdf", blob_path="lost.pdf",
                              created_at=datetime.now(timezone.utc) - timedelta(days=30)))
            await db.commit()
            db.add(ConversationAttachment(conversation_id=cid, user_id=self.user, attachment_type="file", attachment_id=aid))
            await db.commit()
        rep = await self.run_rows({cleaner.LIBRARY_MISSING: None})
        self.assertEqual(rep.results, [])                                              # never offered
        state = cleaner_run._State(self.user, self.roots, time.time(), 3600, 0, 10 * MB, 100)
        res = await cleaner_run._apply_library_missing(state, cleaner.Finding(cleaner.LIBRARY_MISSING, "orphans", "t", "d", cleaner.REVIEW),
                                                       cleaner.Item(None, 0, 0, 0.0, "lost.pdf", {"attachment_id": aid}))
        self.assertEqual((res.outcome, res.reason), ("skipped", "linked"))
        async with AsyncSessionLocal() as db:
            self.assertIsNotNone(await db.get(Attachment, aid))

    async def test_a_library_entry_whose_file_came_back_is_left_alone(self):
        from core.db.models import Attachment
        from core.db.session import AsyncSessionLocal
        aid = str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            db.add(Attachment(id=aid, user_id=self.user, attachment_type="file", filename="back.pdf", blob_path="back.pdf",
                              created_at=datetime.now(timezone.utc) - timedelta(days=30)))
            await db.commit()
        put(self.ws / self.user / "files" / "back.pdf")
        state = cleaner_run._State(self.user, self.roots, time.time(), 3600, 0, 10 * MB, 100)
        res = await cleaner_run._apply_library_missing(state, cleaner.Finding(cleaner.LIBRARY_MISSING, "orphans", "t", "d", cleaner.REVIEW),
                                                       cleaner.Item(None, 0, 0, 0.0, "back.pdf", {"attachment_id": aid}))
        self.assertEqual(res.outcome, "skipped")

    async def test_old_working_files_are_cleared_and_the_folder_and_its_link_stay(self):
        cid = await make_chat(self.user, age_days=100)
        d = self.ws / self.user / "conversations" / cid
        put(d / "out.txt", 60, 100)
        put(d / "sub" / "more.txt", 40, 100)
        put(d / ".project_link", 10, 100)
        rep = await self.run_rows({cleaner.SCRATCH_FILES: None})
        self.assertEqual([(r.outcome, r.bytes) for r in rep.results], [("deleted", 100)])
        self.assertTrue(d.is_dir() and (d / ".project_link").exists())
        self.assertFalse((d / "out.txt").exists() or (d / "sub").exists())

    async def test_old_restore_points_are_removed(self):
        cid = await make_chat(self.user, age_days=100)
        r = self.tr / self.user / "conversations" / cid / "restore"
        put(r / "p1" / "blob", 70, 100)
        rep = await self.run_rows({cleaner.RESTORE_POINTS: None})
        self.assertEqual([r_.outcome for r_ in rep.results], ["deleted"])
        self.assertFalse(r.exists())

    async def test_a_chat_with_a_run_in_progress_keeps_its_working_files(self):
        cid = await make_chat(self.user, age_days=100)
        d = self.ws / self.user / "conversations" / cid
        put(d / "out.txt", 60, 100)
        with patch.object(cleaner, "is_busy", return_value=True):
            rep = await self.run_rows({cleaner.SCRATCH_FILES: None})
        self.assertEqual(rep.results, [])
        self.assertTrue((d / "out.txt").exists())
        state = cleaner_run._State(self.user, self.roots, time.time(), 3600, 0, 10 * MB, 100)
        item = cleaner.Item(None, 60, 1, 0.0, "A chat", {"conversation_id": cid, "dirs": [str(d)]})
        with patch.object(cleaner, "is_busy", return_value=True):
            res = await cleaner_run._apply_chat_files(state, cleaner.Finding(cleaner.SCRATCH_FILES, "scratch", "t", "d", cleaner.CHECK_FIRST), item)
        self.assertEqual((res.outcome, res.reason), ("skipped", "in_use"))
        self.assertTrue((d / "out.txt").exists())


class TestDatabase(Base):

    def make_db(self):
        db = self.dbdir / "eva.db"
        con = sqlite3.connect(db)
        con.execute("create table t (x blob)")
        con.executemany("insert into t values (?)", [(b"x" * 100000,) for _ in range(120)])
        con.commit()
        con.execute("delete from t")
        con.commit()
        con.close()
        return db

    async def test_compacting_gives_the_space_back(self):
        db = self.make_db()
        before = db.stat().st_size
        rep = await self.run_rows({cleaner.DATABASE_SPACE: None})
        self.assertEqual([r.outcome for r in rep.results], ["compacted"])
        self.assertLess(db.stat().st_size, before // 10)
        self.assertEqual(rep.results[0].bytes, before - db.stat().st_size)

    async def test_it_waits_while_a_run_is_in_progress(self):
        db = self.make_db()
        before = db.stat().st_size
        with patch("core.execution.execution_registry.list_running_for_user", return_value=[object()]):
            rep = await self.run_rows({cleaner.DATABASE_SPACE: None})
        self.assertEqual([(r.outcome, r.reason) for r in rep.results], [("skipped", "in_use")])
        self.assertEqual(db.stat().st_size, before)

    async def test_a_database_in_use_is_reported_not_raised(self):
        self.make_db()
        with patch("sqlite3.connect", side_effect=sqlite3.OperationalError("database is locked")):
            rep = await self.run_rows({cleaner.DATABASE_SPACE: None}, known=cleaner.Known(self.user, db_reclaim_bytes=50 * MB))
        self.assertEqual([(r.outcome, r.reason) for r in rep.results], [("failed", "busy")])
        self.assertIn("database is in use", rep.results[0].message)

    async def test_not_enough_free_disk_means_it_does_not_try(self):
        db = self.make_db()
        before = db.stat().st_size
        with patch("core.storage.disk_guard.usage", return_value={"free_bytes": 10, "total_bytes": 100}):
            rep = await self.run_rows({cleaner.DATABASE_SPACE: None})
        self.assertEqual([(r.outcome, r.reason) for r in rep.results], [("skipped", "disk_space")])
        self.assertEqual(db.stat().st_size, before)


class TestChats(Base):

    async def chat_with_files(self, **kw):
        cid = await make_chat(self.user, **kw)
        put(self.ws / self.user / "conversations" / cid / "work.txt", 40, 30)
        put(self.tr / self.user / "conversations" / cid / "0001.jsonl", 60, 30)
        return cid

    async def test_an_unused_chat_goes_to_the_trash_with_its_row_and_comes_back_whole(self):
        cid = await self.chat_with_files(title="Weekly report")
        rec, scr = self.tr / self.user / "conversations" / cid, self.ws / self.user / "conversations" / cid
        rep = await self.run_rows({cleaner.EMPTY_CONVERSATIONS: None})
        self.assertEqual([(r.outcome, r.bytes, r.title) for r in rep.results], [("trashed", 100, "Weekly report")])
        self.assertFalse(await chat_exists(cid))
        self.assertFalse(rec.exists() or scr.exists())
        (entry,) = trash.list_entries(self.user)
        self.assertEqual((entry.kind, entry.title), ("conversation", "Weekly report"))
        back = await cleaner_run.restore_item(self.user, entry.id, self.roots)
        self.assertEqual(back.id, entry.id)
        self.assertTrue(await chat_exists(cid))
        self.assertTrue((rec / "0001.jsonl").exists() and (scr / "work.txt").exists())
        self.assertEqual(trash.list_entries(self.user), [])
        from core.db.models import Conversation
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            row = await db.get(Conversation, cid)
        self.assertEqual((row.title, row.user_id), ("Weekly report", self.user))

    async def test_a_chat_that_never_had_a_folder_still_goes_and_comes_back(self):
        cid = await make_chat(self.user, title="Bare")
        rep = await self.run_rows({cleaner.EMPTY_CONVERSATIONS: None})
        self.assertEqual([r.outcome for r in rep.results], ["trashed"])
        self.assertFalse(await chat_exists(cid))
        (entry,) = trash.list_entries(self.user)
        await cleaner_run.restore_item(self.user, entry.id, self.roots)
        self.assertTrue(await chat_exists(cid))

    async def test_a_large_chat_is_deleted_at_once_with_its_row_and_folders(self):
        cid = await self.chat_with_files()
        with patch("config.settings.CLEANUP_TRASH_MAX_ITEM_MB", 0):
            rep = await self.run_rows({cleaner.EMPTY_CONVERSATIONS: None})
        self.assertEqual([r.outcome for r in rep.results], ["deleted"])
        self.assertFalse(await chat_exists(cid))
        self.assertFalse((self.tr / self.user / "conversations" / cid).exists())
        self.assertEqual(trash.list_entries(self.user), [])

    async def test_when_the_rows_cannot_go_the_files_are_put_back(self):
        cid = await self.chat_with_files()
        with patch.object(cleaner_run, "_delete_chat_rows", side_effect=RuntimeError("db locked")):
            rep = await self.run_rows({cleaner.EMPTY_CONVERSATIONS: None})
        self.assertEqual([r.outcome for r in rep.results], ["failed"])
        self.assertTrue(await chat_exists(cid))
        self.assertTrue((self.tr / self.user / "conversations" / cid / "0001.jsonl").exists())
        self.assertEqual(trash.list_entries(self.user), [])

    async def test_a_chat_that_is_not_the_users_is_not_touched(self):
        other = await make_user()
        theirs = await make_chat(other)
        put(self.tr / other / "conversations" / theirs / "0001.jsonl", 10, 30)
        await self.run_rows({cleaner.EMPTY_CONVERSATIONS: None})
        self.assertTrue(await chat_exists(theirs))

    async def test_an_action_aimed_at_another_users_chat_does_nothing_even_if_it_gets_there(self):
        other = await make_user()
        theirs = await make_chat(other)
        state = cleaner_run._State(self.user, self.roots, time.time(), 3600, 0, 10 * MB, 100)
        item = cleaner.Item(None, 100, 2, 0.0, 'x', {'conversation_id': theirs, 'project_id': None})
        res = await cleaner_run._apply_chat(state, cleaner.Finding(cleaner.EMPTY_CONVERSATIONS, 'conversations', 't', 'd', cleaner.REVIEW), item)
        self.assertEqual((res.outcome, res.reason), ('skipped', 'gone'))
        self.assertTrue(await chat_exists(theirs))

    async def test_a_chat_with_a_run_in_progress_is_skipped_at_the_action_too(self):
        cid = await self.chat_with_files()
        state = cleaner_run._State(self.user, self.roots, time.time(), 3600, 0, 10 * MB, 100)
        item = cleaner.Item(None, 100, 2, 0.0, "x", {"conversation_id": cid, "project_id": None})
        with patch.object(cleaner, "is_busy", return_value=True):
            res = await cleaner_run._apply_chat(state, cleaner.Finding(cleaner.EMPTY_CONVERSATIONS, "conversations", "t", "d", cleaner.REVIEW), item)
        self.assertEqual((res.outcome, res.reason), ("skipped", "in_use"))
        self.assertTrue(await chat_exists(cid))

    async def test_a_restore_never_overwrites_a_chat_that_exists_again(self):
        cid = await self.chat_with_files()
        await self.run_rows({cleaner.EMPTY_CONVERSATIONS: None})
        (entry,) = trash.list_entries(self.user)
        from core.db.models import Conversation
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            db.add(Conversation(id=cid, user_id=self.user, title="new one"))
            await db.commit()
        with self.assertRaises(trash.Conflict):
            await cleaner_run.restore_item(self.user, entry.id, self.roots)
        self.assertEqual(len(trash.list_entries(self.user)), 1)

    async def test_a_restore_that_cannot_move_the_folders_removes_the_row_it_added(self):
        cid = await self.chat_with_files()
        await self.run_rows({cleaner.EMPTY_CONVERSATIONS: None})
        (entry,) = trash.list_entries(self.user)
        (self.tr / self.user / "conversations" / cid).mkdir(parents=True)                    # something is in the way
        with self.assertRaises(trash.Conflict):
            await cleaner_run.restore_item(self.user, entry.id, self.roots)
        self.assertFalse(await chat_exists(cid))                                              # the row it added is gone again

    async def test_a_restore_of_a_missing_item_is_not_found(self):
        with self.assertRaises(trash.NotFound):
            await cleaner_run.restore_item(self.user, "0" * 32, self.roots)


class TestTrashAndPurge(Base):

    def trashed(self, age_days=0, title="t"):
        d = put(self.ws / self.user / "conversations" / str(uuid.uuid4()) / "a.txt", 50, 100).parent
        return trash.add(self.user, "conversation_leftovers", title, [d], now=time.time() - age_days * DAY)

    async def test_the_purge_removes_only_what_expired_and_tells_the_user(self):
        old, new = self.trashed(age_days=9), self.trashed(age_days=1)
        with patch("core.events_publisher.publish_user_event", new=AsyncMock()) as pub:
            out = await cleaner_run.purge_expired()
        self.assertEqual((out[self.user]["items"], out[self.user]["bytes"]), (1, 50))
        self.assertEqual([e.id for e in trash.list_entries(self.user)], [new.id])
        names = [c.args[1] for c in pub.await_args_list if c.args[0] == self.user]
        self.assertEqual(names, ["cleanup.trash_purge_started", "cleanup.trash_purge_finished"])
        started, finished = [c for c in pub.await_args_list if c.args[0] == self.user]
        self.assertEqual((started.kwargs["extra"]["items"], finished.kwargs["extra"]["items"]), (1, 1))
        self.assertIn("1 old item", started.kwargs["summary"])
        self.assertEqual(trash.last_purge(self.user)["items"], 1)
        self.assertEqual(trash.read_log(self.user)[0]["action"], "purged")

    async def test_nothing_expired_means_no_events(self):
        self.trashed(age_days=1)
        with patch("core.events_publisher.publish_user_event", new=AsyncMock()) as pub:
            out = await cleaner_run.purge_expired()
        self.assertEqual(out.get(self.user), None)
        self.assertNotIn(self.user, [c.args[0] for c in pub.await_args_list])

    async def test_an_item_that_cannot_be_removed_is_reported_in_the_event(self):
        self.trashed(age_days=9)
        with patch("core.events_publisher.publish_user_event", new=AsyncMock()) as pub, \
             patch("core.storage.trash.remove_path", side_effect=OSError("in use")):
            out = await cleaner_run.purge_expired()
        self.assertEqual(out[self.user]["failed"], 1)
        finished = [c for c in pub.await_args_list if c.args[1] == "cleanup.trash_purge_finished"][-1]
        self.assertIn("could not be removed", finished.kwargs["summary"])

    async def test_the_users_can_remove_one_item_or_everything_before_the_time(self):
        a, b = self.trashed(), self.trashed()
        await cleaner_run.remove_item(self.user, a.id)
        self.assertEqual([e.id for e in trash.list_entries(self.user)], [b.id])
        self.trashed()
        out = await cleaner_run.empty_trash(self.user)
        self.assertEqual((out["removed"], out["failed"]), (2, 0))
        self.assertEqual(trash.list_entries(self.user), [])
        self.assertEqual([l["action"] for l in trash.read_log(self.user)][:2], ["emptied_trash", "removed_from_trash"])

    async def test_the_cleanup_loop_has_a_trash_purge_pass(self):
        import inspect
        from core.tasks import cleanup
        self.assertIn('_run_pass_with_retry("Trash purge", _purge_trash)', inspect.getsource(cleanup.workspace_cleanup_loop))
        self.trashed(age_days=9)
        with patch("core.events_publisher.publish_user_event", new=AsyncMock()):
            summary = await cleanup._purge_trash()
        self.assertGreaterEqual(summary["items"], 1)


class TestEndpoints(Base):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        p = patch.object(Roots, "from_settings", classmethod(lambda cls: self.roots))
        p.start()
        self.addCleanup(p.stop)
        self.auth = {"user_id": self.user}

    async def test_a_run_needs_confirmation_a_known_row_and_a_selection(self):
        from api import cleanup
        with self.assertRaises(HTTPException) as cm:
            await cleanup.cleanup_run(cleanup.RunRequest(row_ids=[cleaner.TEMP_LEFTOVERS]), auth=self.auth)
        self.assertEqual((cm.exception.status_code, cm.exception.detail["code"]), (422, "confirmation_required"))
        with self.assertRaises(HTTPException) as cm:
            await cleanup.cleanup_run(cleanup.RunRequest(row_ids=["registry"], confirm=True), auth=self.auth)
        self.assertEqual(cm.exception.detail["code"], "unknown_row")
        with self.assertRaises(HTTPException) as cm:
            await cleanup.cleanup_run(cleanup.RunRequest(confirm=True), auth=self.auth)
        self.assertEqual(cm.exception.detail["code"], "nothing_selected")

    async def test_scan_run_trash_restore_delete_and_log_through_the_endpoints(self):
        from api import cleanup
        d = put(self.ws / self.user / "conversations" / str(uuid.uuid4()) / "a.txt", 300, 100).parent
        scan = await cleanup.cleanup_scan(cleanup.ScanRequest(categories=["orphans"]), auth=self.auth)
        (row,) = [r for r in scan.rows if r.kind == cleaner.CONVERSATION_LEFTOVERS]
        self.assertEqual((row.action, row.recoverable_for_days, row.items[0].title), ("trash", 7, "Leftover of a deleted chat"))
        self.assertNotIn(str(self.tmp), scan.model_dump_json())
        run = await cleanup.cleanup_run(cleanup.RunRequest(selections=[cleanup.Selection(id=row.id, item_ids=[row.items[0].id])], confirm=True),
                                        auth=self.auth)
        self.assertEqual((run.totals.trashed_items, run.totals.trashed_bytes, run.totals.failed), (1, 300, 0))
        self.assertFalse(d.exists())
        listing = await cleanup.cleanup_trash(auth=self.auth)
        (item,) = listing.items
        self.assertEqual((item.bytes, item.days_left, listing.kept_for_days, listing.last_purge), (300, 7, 7, None))
        self.assertNotIn(str(self.tmp), listing.model_dump_json())
        back = await cleanup.cleanup_trash_restore(cleanup.RestoreRequest(item_id=item.id), auth=self.auth)
        self.assertEqual(back.id, item.id)
        self.assertTrue(d.exists())
        with self.assertRaises(HTTPException) as cm:
            await cleanup.cleanup_trash_restore(cleanup.RestoreRequest(item_id=item.id), auth=self.auth)
        self.assertEqual(cm.exception.status_code, 404)
        log = await cleanup.cleanup_log(limit=10, auth=self.auth)
        self.assertEqual([e["action"] for e in log["entries"]][:2], ["restored", "trashed"])
        self.assertNotIn(str(self.tmp), str(log))

    async def test_a_restore_that_would_overwrite_is_a_409_and_a_delete_is_a_404_when_it_is_gone(self):
        from api import cleanup
        d = put(self.ws / self.user / "conversations" / str(uuid.uuid4()) / "a.txt", 30, 100).parent
        e = trash.add(self.user, "k", "t", [d])
        d.mkdir(parents=True)
        with self.assertRaises(HTTPException) as cm:
            await cleanup.cleanup_trash_restore(cleanup.RestoreRequest(item_id=e.id), auth=self.auth)
        self.assertEqual((cm.exception.status_code, cm.exception.detail["code"]), (409, "conflict"))
        out = await cleanup.cleanup_trash_delete(e.id, auth=self.auth)
        self.assertEqual((out["removed"], out["bytes"]), (True, 30))
        with self.assertRaises(HTTPException) as cm:
            await cleanup.cleanup_trash_delete(e.id, auth=self.auth)
        self.assertEqual(cm.exception.status_code, 404)

    async def test_emptying_the_trash_and_the_last_purge_in_the_list(self):
        from api import cleanup
        for _ in range(2):
            trash.add(self.user, "k", "t", [put(self.ws / self.user / "conversations" / str(uuid.uuid4()) / "a.txt", 10, 100).parent])
        trash.purge_entries(self.user, [], now=time.time())
        listing = await cleanup.cleanup_trash(auth=self.auth)
        self.assertIsNotNone(listing.last_purge)
        out = await cleanup.cleanup_trash_empty(auth=self.auth)
        self.assertEqual((out["removed_items"], out["bytes"], out["failed"]), (2, 20, 0))

    async def test_a_run_while_another_runs_is_a_409(self):
        from api import cleanup
        with patch.object(cleaner_run, "run", side_effect=cleaner_run.AlreadyRunning()):
            with self.assertRaises(HTTPException) as cm:
                await cleanup.cleanup_run(cleanup.RunRequest(row_ids=[cleaner.TEMP_LEFTOVERS], confirm=True), auth=self.auth)
        self.assertEqual((cm.exception.status_code, cm.exception.detail["code"]), (409, "cleanup_running"))

    async def test_the_selection_shapes_merge_as_intended(self):
        from api import cleanup
        sel = cleanup._selections(cleanup.RunRequest(row_ids=["temp_leftovers"], selections=[
            cleanup.Selection(id="temp_leftovers", item_ids=["a"]), cleanup.Selection(id="scratch_files", item_ids=["b"]),
            cleanup.Selection(id="scratch_files", item_ids=["c"]), cleanup.Selection(id="index_leftovers")]))
        self.assertEqual(sel, {"temp_leftovers": None, "scratch_files": ["b", "c"], "index_leftovers": None})

    async def test_the_routes_exist(self):
        from api import cleanup
        paths = {(r.path, tuple(sorted(r.methods))) for r in cleanup.router.routes}
        for want in (("/cleanup/scan", ("POST",)), ("/cleanup/run", ("POST",)), ("/cleanup/trash", ("GET",)), ("/cleanup/trash", ("DELETE",)),
                     ("/cleanup/trash/restore", ("POST",)), ("/cleanup/trash/{item_id}", ("DELETE",)), ("/cleanup/log", ("GET",))):
            self.assertIn(want, paths)


if __name__ == "__main__":
    unittest.main()
