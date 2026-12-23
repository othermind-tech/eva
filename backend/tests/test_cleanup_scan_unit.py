"""
P-21 slice 1: the manual cleaner's read-only scan for leftovers (core/storage/cleaner.py, POST /cleanup/scan).

  1. each kind of leftover is found, and what is NOT a leftover is not (known ids, other names, other users, recent things, links)
  2. sizes, counts and the trash-or-delete decision per item and per row
  3. the scan is read-only, bounded, and one scanner failing does not hide the others
  4. the database side (what is "known") and the endpoint: rows only for kinds with something found, no paths in an answer,
     only a safe row is ticked by default, an unknown category is refused
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import shutil
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from fastapi import HTTPException

from core.storage import cleaner, usage
from core.storage.cleaner import Known, Roots

OLD = 3 * 3600                       # seconds: older than the one-hour guard
USER = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


def uid():
    return str(uuid.uuid4())


def put(path: pathlib.Path, size: int = 10, age: float = OLD) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    t = time.time() - age
    os.utime(path, (t, t))
    return path


def tree_state(root: pathlib.Path):
    out = []
    for dirpath, dirs, files in os.walk(root):
        out.append((dirpath, tuple(sorted(dirs)), tuple(sorted((f, os.path.getsize(os.path.join(dirpath, f)), os.path.getmtime(os.path.join(dirpath, f))) for f in files))))
    return sorted(out)


class Base(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-cleanup-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws, self.tr, self.dbdir = self.tmp / "ws", self.tmp / "tr", self.tmp / "db"
        for p in (self.ws, self.tr, self.dbdir):
            p.mkdir()
        self.roots = Roots(self.ws, self.tr, self.dbdir)
        self.known = Known(user_id=USER, all_user_ids={USER})

    def budget(self, n=100000):
        return usage.Budget(n, 30)

    def run_kind(self, kind, known=None, now=None, min_age=60):
        out = cleaner.scan_blocking(self.roots, known or self.known, [kind], self.budget(), now, min_age)
        return out[0]


class TestConversationLeftovers(Base):

    def test_a_scratch_folder_and_a_record_of_a_deleted_chat_are_found(self):
        cid = uid()
        put(self.ws / USER / "conversations" / cid / "notes.txt", 100)
        put(self.tr / USER / "conversations" / cid / "segment-0001.jsonl", 50)
        f = self.run_kind(cleaner.CONVERSATION_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes, f.files), (2, 150, 2))
        self.assertIn("1 chat ", f.detail)                      # two folders, one chat
        self.assertEqual(f.safety, cleaner.SAFE)

    def test_a_chat_that_exists_is_not_a_leftover(self):
        cid = uid()
        put(self.ws / USER / "conversations" / cid / "a.txt")
        put(self.tr / USER / "conversations" / cid / "b.jsonl")
        self.known.conversation_ids.add(cid)
        self.assertEqual(self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items, [])

    def test_conversations_inside_projects_are_found(self):
        cid = uid()
        put(self.ws / USER / "projects" / uid() / "conversations" / cid / "a.txt", 7)
        put(self.tr / USER / "projects" / uid() / "conversations" / cid / "b.jsonl", 5)
        f = self.run_kind(cleaner.CONVERSATION_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes), (2, 12))

    def test_a_folder_that_is_not_named_like_a_chat_is_never_listed(self):
        put(self.ws / USER / "conversations" / "scratch" / "a.txt")
        put(self.ws / USER / "conversations" / "daemon_abc" / "a.txt")
        put(self.ws / USER / "conversations" / "not-a-uuid-1234" / "a.txt")
        self.assertEqual(self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items, [])

    def test_another_users_folders_are_not_touched(self):
        put(self.ws / OTHER / "conversations" / uid() / "a.txt")
        self.assertEqual(self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items, [])

    def test_something_changed_in_the_last_hour_is_skipped(self):
        put(self.ws / USER / "conversations" / uid() / "a.txt", age=600)
        self.assertEqual(self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items, [])
        put(self.ws / USER / "conversations" / uid() / "a.txt", age=OLD)
        self.assertEqual(len(self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items), 1)

    def test_a_folder_with_one_recent_file_is_skipped_as_a_whole(self):
        cid = uid()
        put(self.ws / USER / "conversations" / cid / "old.txt", age=OLD)
        put(self.ws / USER / "conversations" / cid / "new.txt", age=10)
        self.assertEqual(self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items, [])

    def test_the_age_guard_is_a_setting(self):
        put(self.ws / USER / "conversations" / uid() / "a.txt", age=600)
        self.assertEqual(len(self.run_kind(cleaner.CONVERSATION_LEFTOVERS, min_age=5).items), 1)

    def test_an_empty_leftover_folder_is_found_by_its_own_time(self):
        d = self.ws / USER / "conversations" / uid()
        d.mkdir(parents=True)
        t = time.time() - OLD
        os.utime(d, (t, t))
        f = self.run_kind(cleaner.CONVERSATION_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes, f.files), (1, 0, 0))

    def test_a_link_is_not_followed(self):
        target = self.tmp / "outside"
        put(target / "precious.txt", 999)
        link = self.ws / USER / "conversations" / uid()
        link.parent.mkdir(parents=True)
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this system does not allow creating a symbolic link")
        self.assertEqual(self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items, [])


class TestDaemonLeftovers(Base):

    def test_the_runs_of_a_deleted_daemon_are_found_and_a_live_one_is_not(self):
        gone, live = uid(), uid()
        put(self.tr / USER / "daemons" / gone / "runs" / "r1" / "s.jsonl", 40)
        put(self.tr / USER / "daemons" / live / "runs" / "r1" / "s.jsonl", 40)
        self.known.daemon_ids.add(live)
        f = self.run_kind(cleaner.DAEMON_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes), (1, 40))
        self.assertEqual(f.items[0].path.name, gone)

    def test_other_names_and_recent_runs_are_skipped(self):
        put(self.tr / USER / "daemons" / "my-daemon" / "runs" / "r" / "s.jsonl")
        put(self.tr / USER / "daemons" / uid() / "runs" / "r" / "s.jsonl", age=60)
        self.assertEqual(self.run_kind(cleaner.DAEMON_LEFTOVERS).items, [])


class TestLibraryLeftovers(Base):

    def test_a_file_no_entry_lists_is_found_and_a_listed_one_is_not(self):
        put(self.ws / USER / "files" / "listed.pdf", 30)
        put(self.ws / USER / "files" / "lost.pdf", 70)
        self.known.blob_names[None] = {"listed.pdf"}
        f = self.run_kind(cleaner.LIBRARY_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes), (1, 70))

    def test_a_project_library_is_checked_against_that_projects_entries(self):
        pid = uid()
        put(self.ws / USER / "projects" / pid / "files" / "a.txt", 5)
        self.known.blob_names[None] = {"a.txt"}                 # listed in the global library, not in this project
        self.assertEqual(len(self.run_kind(cleaner.LIBRARY_LEFTOVERS).items), 1)
        self.known.blob_names[pid] = {"a.txt"}
        self.assertEqual(self.run_kind(cleaner.LIBRARY_LEFTOVERS).items, [])

    def test_folders_in_the_library_and_recent_files_are_ignored(self):
        (self.ws / USER / "files" / "sub").mkdir(parents=True)
        put(self.ws / USER / "files" / "new.txt", age=30)
        self.assertEqual(self.run_kind(cleaner.LIBRARY_LEFTOVERS).items, [])

    def test_no_library_is_fine(self):
        self.assertEqual(self.run_kind(cleaner.LIBRARY_LEFTOVERS).items, [])


class TestUserLeftovers(Base):

    def test_folders_of_an_unknown_account_are_found_in_both_stores_and_need_a_check(self):
        gone = uid()
        put(self.ws / gone / "conversations" / uid() / "a.txt", 20)
        put(self.tr / gone / "conversations" / uid() / "b.jsonl", 30)
        f = self.run_kind(cleaner.USER_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes, f.safety), (2, 50, cleaner.CHECK_FIRST))

    def test_known_accounts_the_scanned_user_and_other_names_are_not_listed(self):
        known_user = uid()
        self.known.all_user_ids.add(known_user)
        put(self.ws / known_user / "a.txt")
        put(self.ws / USER / "a.txt")
        put(self.ws / "chroma_db" / "a.bin")
        put(self.ws / "demo-user" / "a.txt")
        self.assertEqual(self.run_kind(cleaner.USER_LEFTOVERS).items, [])

    def test_a_recent_account_folder_is_skipped(self):
        put(self.ws / uid() / "a.txt", age=20)
        self.assertEqual(self.run_kind(cleaner.USER_LEFTOVERS).items, [])


class TestTempLeftovers(Base):

    def test_an_interrupted_conversion_and_a_database_backup_are_found(self):
        put(self.tr / USER / "conversations" / ".converting-abc" / "x.tmp", 11)
        put(self.dbdir / "eva.db.bak_20260101", 22)
        put(self.dbdir / "eva.db", 999)
        f = self.run_kind(cleaner.TEMP_LEFTOVERS)
        self.assertEqual(sorted(i.bytes for i in f.items), [11, 22])

    def test_the_live_database_and_other_files_are_never_listed(self):
        put(self.dbdir / "eva.db", 5)
        put(self.dbdir / "eva.db-wal", 5)
        put(self.dbdir / "notes.txt", 5)
        self.assertEqual(self.run_kind(cleaner.TEMP_LEFTOVERS).items, [])

    def test_no_database_folder_is_fine(self):
        self.roots.database_dir = None
        self.assertEqual(self.run_kind(cleaner.TEMP_LEFTOVERS).items, [])


class TestActionPerItem(Base):

    def test_what_rebuilds_itself_is_always_deleted_outright(self):
        self.assertEqual(cleaner.item_action(cleaner.TEMP_LEFTOVERS, 1, 100), cleaner.DELETE)

    def test_small_things_go_to_the_trash_and_large_ones_are_deleted_outright(self):
        mb = 1024 * 1024
        self.assertEqual(cleaner.item_action(cleaner.CONVERSATION_LEFTOVERS, 100 * mb, 100), cleaner.TRASH)
        self.assertEqual(cleaner.item_action(cleaner.CONVERSATION_LEFTOVERS, 100 * mb + 1, 100), cleaner.DELETE)

    def test_the_limit_is_a_setting(self):
        mb = 1024 * 1024
        with patch("config.settings.CLEANUP_TRASH_MAX_ITEM_MB", 1):
            self.assertEqual(cleaner.item_action(cleaner.LIBRARY_LEFTOVERS, 2 * mb), cleaner.DELETE)
            self.assertEqual(cleaner.item_action(cleaner.LIBRARY_LEFTOVERS, mb // 2), cleaner.TRASH)

    def test_a_row_is_mixed_when_its_items_differ(self):
        mb = 1024 * 1024
        f = cleaner.Finding(cleaner.LIBRARY_LEFTOVERS, "orphans", "t", "d", cleaner.SAFE,
                            [cleaner.Item(pathlib.Path("a"), 5 * mb), cleaner.Item(pathlib.Path("b"), 300 * mb)])
        self.assertEqual(cleaner.row_action(f, 100), (cleaner.MIXED, 5 * mb, 300 * mb))

    def test_a_row_of_small_items_is_trash_and_of_large_ones_delete(self):
        mb = 1024 * 1024
        small = cleaner.Finding(cleaner.LIBRARY_LEFTOVERS, "orphans", "t", "d", cleaner.SAFE, [cleaner.Item(pathlib.Path("a"), mb)])
        big = cleaner.Finding(cleaner.LIBRARY_LEFTOVERS, "orphans", "t", "d", cleaner.SAFE, [cleaner.Item(pathlib.Path("a"), 500 * mb)])
        self.assertEqual(cleaner.row_action(small, 100)[0], cleaner.TRASH)
        self.assertEqual(cleaner.row_action(big, 100)[0], cleaner.DELETE)

    def test_a_row_with_nothing_has_nothing_to_do(self):
        f = cleaner.Finding(cleaner.LIBRARY_LEFTOVERS, "orphans", "t", "d", cleaner.SAFE, [])
        self.assertEqual(cleaner.row_action(f, 100), (cleaner.DELETE, 0, 0))


class TestScanRules(Base):

    def make_everything(self):
        put(self.ws / USER / "conversations" / uid() / "a.txt", 10)
        put(self.tr / USER / "daemons" / uid() / "runs" / "r" / "s.jsonl", 10)
        put(self.ws / USER / "files" / "lost.txt", 10)
        put(self.ws / uid() / "a.txt", 10)
        put(self.dbdir / "eva.db.bak_1", 10)

    def test_the_scan_changes_nothing(self):
        self.make_everything()
        before = (tree_state(self.ws), tree_state(self.tr), tree_state(self.dbdir))
        out = cleaner.scan_blocking(self.roots, self.known, cleaner.FILE_ORPHAN_KINDS, self.budget(), None, 60)
        self.assertEqual(len(out), 5)
        self.assertTrue(all(f.items for f in out))
        self.assertEqual(before, (tree_state(self.ws), tree_state(self.tr), tree_state(self.dbdir)))

    def test_a_scanner_that_fails_does_not_hide_the_others(self):
        self.make_everything()

        def boom(*a, **k):
            raise RuntimeError("disk error")
        with patch.dict(cleaner._SCANNERS, {cleaner.DAEMON_LEFTOVERS: boom}):
            with self.assertLogs("core.storage.cleaner", "WARNING"):
                out = cleaner.scan_blocking(self.roots, self.known, cleaner.FILE_ORPHAN_KINDS, self.budget(), None, 60)
        self.assertEqual({f.kind for f in out}, set(cleaner.FILE_ORPHAN_KINDS) - {cleaner.DAEMON_LEFTOVERS})

    def test_a_walk_that_runs_out_of_budget_says_so(self):
        for _ in range(30):
            put(self.ws / USER / "conversations" / uid() / "a.txt")
        b = usage.Budget(5, 30)
        f = cleaner.scan_blocking(self.roots, self.known, [cleaner.CONVERSATION_LEFTOVERS], b, None, 60)[0]
        self.assertTrue(f.truncated)
        self.assertTrue(b.truncated)

    def test_an_unknown_kind_is_ignored(self):
        self.assertEqual(cleaner.scan_blocking(self.roots, self.known, ["nonsense"], self.budget(), None, 60), [])

    def test_ids_are_the_kinds_and_carry_no_path(self):
        self.make_everything()
        for f in cleaner.scan_blocking(self.roots, self.known, cleaner.FILE_ORPHAN_KINDS, self.budget(), None, 60):
            self.assertEqual(f.id, f.kind)
            self.assertNotIn(str(self.tmp), f.title + f.detail)

    def test_the_numbers_add_up(self):
        put(self.ws / USER / "conversations" / uid() / "a.txt", 100)
        put(self.ws / USER / "conversations" / uid() / "b" / "c.txt", 50)
        f = self.run_kind(cleaner.CONVERSATION_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes, f.files), (2, 150, 2))
        self.assertGreater(f.newest, 0)


class TestWithDatabase(unittest.IsolatedAsyncioTestCase):
    """What the database says exists, and the endpoint, on the test database."""

    async def asyncSetUp(self):
        from core.db.models import User
        from core.db.session import AsyncSessionLocal
        self.user = f"{uuid.uuid4()}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@test.local", username=self.user, password_hash="x"))
            await db.commit()
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-cleanup-db-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.roots = Roots(self.tmp / "ws", self.tmp / "tr", self.tmp / "db")
        for p in (self.roots.workspace, self.roots.transcripts, self.roots.database_dir):
            p.mkdir()

    async def test_load_known_reads_what_exists_for_this_user_only(self):
        from core.db.models import Attachment, Conversation, DaemonConfig
        from core.db.session import AsyncSessionLocal
        other = str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            mine_c, theirs_c = Conversation(user_id=self.user, title="m"), Conversation(user_id=other, title="t")
            d = DaemonConfig(user_id=self.user, name="dd", description="d", trigger_message="t", system_prompt="s", tools=[], max_steps=3)
            a1 = Attachment(user_id=self.user, attachment_type="file", filename="a.txt", blob_path="a.txt", project_id=None)
            a2 = Attachment(user_id=self.user, attachment_type="file", filename="b.txt", blob_path="b.txt", project_id="p1")
            a3 = Attachment(user_id=other, attachment_type="file", filename="z.txt", blob_path="z.txt", project_id=None)
            db.add_all([mine_c, theirs_c, d, a1, a2, a3])
            await db.commit()
            ids = (mine_c.id, theirs_c.id, d.id)
        known = await cleaner.load_known(self.user)
        self.assertEqual(known.conversation_ids, {ids[0]})
        self.assertEqual(known.daemon_ids, {ids[2]})
        self.assertEqual(known.blob_names, {None: {"a.txt"}, "p1": {"b.txt"}})
        self.assertIn(self.user, known.all_user_ids)

    async def test_scan_end_to_end_finds_a_leftover_and_not_a_live_chat(self):
        from core.db.models import Conversation
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            live = Conversation(user_id=self.user, title="live")
            db.add(live)
            await db.commit()
            live_id = live.id
        gone = str(uuid.uuid4())
        put(self.roots.workspace / self.user / "conversations" / live_id / "a.txt", 10)
        put(self.roots.workspace / self.user / "conversations" / gone / "a.txt", 33)
        findings, truncated = await cleaner.scan(self.user, roots=self.roots)
        by = {f.kind: f for f in findings}
        self.assertEqual(by[cleaner.CONVERSATION_LEFTOVERS].bytes, 33)
        self.assertFalse(truncated)

    async def test_the_endpoint_lists_only_kinds_with_something_and_carries_no_path(self):
        from api import cleanup
        put(self.roots.workspace / self.user / "conversations" / str(uuid.uuid4()) / "a.txt", 40)
        put(self.roots.database_dir / "eva.db.bak_x", 60)
        real_scan = cleaner.scan

        async def scoped(user_id, categories=None, **kw):
            return await real_scan(user_id, categories, roots=self.roots)
        with patch.object(cleaner, "scan", new=scoped):
            resp = await cleanup.cleanup_scan(None, auth={"user_id": self.user})
        kinds = {r.kind for r in resp.rows}
        self.assertEqual(kinds, {cleaner.CONVERSATION_LEFTOVERS, cleaner.TEMP_LEFTOVERS})
        self.assertNotIn(str(self.tmp), resp.model_dump_json())
        row = {r.kind: r for r in resp.rows}
        self.assertEqual((row[cleaner.CONVERSATION_LEFTOVERS].bytes, row[cleaner.CONVERSATION_LEFTOVERS].action), (40, "trash"))
        self.assertEqual((row[cleaner.TEMP_LEFTOVERS].bytes, row[cleaner.TEMP_LEFTOVERS].action), (60, "delete"))
        self.assertEqual((resp.totals.rows, resp.totals.bytes, resp.totals.trash_bytes, resp.totals.delete_bytes), (2, 100, 40, 60))
        self.assertTrue(all(r.selected_by_default for r in resp.rows))

    async def test_a_check_first_row_is_not_ticked(self):
        from api import cleanup
        put(self.roots.workspace / str(uuid.uuid4()) / "a.txt", 5)
        real_scan = cleaner.scan

        async def scoped(user_id, categories=None, **kw):
            return await real_scan(user_id, categories, roots=self.roots)
        with patch.object(cleaner, "scan", new=scoped):
            resp = await cleanup.cleanup_scan(None, auth={"user_id": self.user})
        (row,) = [r for r in resp.rows if r.kind == cleaner.USER_LEFTOVERS]
        self.assertEqual((row.safety, row.selected_by_default), ("check_first", False))

    async def test_nothing_to_clean_is_an_empty_list(self):
        from api import cleanup
        real_scan = cleaner.scan

        async def scoped(user_id, categories=None, **kw):
            return await real_scan(user_id, categories, roots=self.roots)
        with patch.object(cleaner, "scan", new=scoped):
            resp = await cleanup.cleanup_scan(None, auth={"user_id": self.user})
        self.assertEqual((resp.rows, resp.totals.rows, resp.totals.bytes), ([], 0, 0))

    async def test_an_unknown_category_is_refused(self):
        from api import cleanup
        with self.assertRaises(HTTPException) as cm:
            await cleanup.cleanup_scan(cleanup.ScanRequest(categories=["orphans", "registry"]), auth={"user_id": self.user})
        self.assertEqual(cm.exception.status_code, 422)
        self.assertEqual(cm.exception.detail["code"], "unknown_category")

    async def test_the_route_exists_and_the_app_includes_the_router(self):
        import inspect
        import main
        from api import cleanup
        self.assertIn(("/cleanup/scan", ("POST",)), {(r.path, tuple(sorted(r.methods))) for r in cleanup.router.routes})
        src = inspect.getsource(main)
        self.assertIn("from api.cleanup import router as cleanup_router", src)
        self.assertIn("app.include_router(cleanup_router)", src)


if __name__ == "__main__":
    unittest.main()
