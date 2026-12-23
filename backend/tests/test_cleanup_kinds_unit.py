"""
P-21: the cleaner's other kinds (beyond the five leftovers of test_cleanup_scan_unit.py): library entries whose file is gone, search
index entries of removed documents, folders of projects that are gone, chats offered for cleaning (never used, every run failed,
untouched for long), old working files and restore points, free space inside the database, and the row model.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import sqlite3
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from core.storage import cleaner, usage
from core.storage.cleaner import AttInfo, ConvInfo, Finding, Item, Known, Roots, VecGroup

DAY = 86400
NOW = 1_800_000_000.0
USER = "11111111-1111-4111-8111-111111111111"


def uid():
    return str(uuid.uuid4())


def put(path: pathlib.Path, size: int = 10, age_days: float = 100) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    t = NOW - age_days * DAY
    os.utime(path, (t, t))
    return path


class Base(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-kinds-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws, self.tr, self.dbdir = self.tmp / "ws", self.tmp / "tr", self.tmp / "db"
        for p in (self.ws, self.tr, self.dbdir):
            p.mkdir()
        self.roots = Roots(self.ws, self.tr, self.dbdir, self.dbdir / "eva.db")
        self.known = Known(user_id=USER, all_user_ids={USER})

    def run_kind(self, kind, min_age=60):
        out = cleaner.scan_blocking(self.roots, self.known, [kind], usage.Budget(100000, 30), NOW, min_age)
        return out[0]

    def chat(self, title="A chat", project=None, created_days=100, updated_days=100, with_message=True, record_files=1):
        cid = uid()
        self.known.conversations.append(ConvInfo(cid, title, project, NOW - created_days * DAY, NOW - updated_days * DAY))
        self.known.conversation_ids.add(cid)
        rec = self.tr / USER / "conversations" / cid
        rec.mkdir(parents=True, exist_ok=True)
        if with_message:
            seg = rec / "0001.jsonl"
            seg.write_text('{"kind":"header"}\n{"kind":"user","canon":{"content":"hello"}}\n', encoding="utf-8")
        else:
            seg = rec / "0001.jsonl"
            seg.write_text('{"kind":"header"}\n{"kind":"note","canon":{"text":"x"}}\n', encoding="utf-8")
        t = NOW - max(created_days, updated_days) * DAY
        os.utime(seg, (t, t))
        return cid


class TestLibraryMissing(Base):

    def att(self, name="a.pdf", blob="a.pdf", project=None, links=0, created_days=100):
        a = AttInfo(uid(), name, blob, project, NOW - created_days * DAY, links)
        self.known.attachments.append(a)
        return a

    def test_an_entry_whose_file_is_gone_is_listed_by_its_file_name(self):
        a = self.att()
        f = self.run_kind(cleaner.LIBRARY_MISSING)
        self.assertEqual([(i.label, i.ref) for i in f.items], [("a.pdf", {"attachment_id": a.id})])
        self.assertEqual(f.safety, cleaner.REVIEW)

    def test_an_entry_whose_file_is_there_is_not(self):
        self.att(blob="here.pdf")
        put(self.ws / USER / "files" / "here.pdf")
        self.assertEqual(self.run_kind(cleaner.LIBRARY_MISSING).items, [])

    def test_a_project_entry_is_checked_in_the_project_library(self):
        pid = uid()
        self.att(blob="p.pdf", project=pid)
        put(self.ws / USER / "files" / "p.pdf")                          # the global library has it, the project's does not
        self.assertEqual(len(self.run_kind(cleaner.LIBRARY_MISSING).items), 1)
        put(self.ws / USER / "projects" / pid / "files" / "p.pdf")
        self.assertEqual(self.run_kind(cleaner.LIBRARY_MISSING).items, [])

    def test_an_entry_a_chat_still_uses_is_left_alone_and_counted(self):
        self.att(links=2)
        f = self.run_kind(cleaner.LIBRARY_MISSING)
        self.assertEqual(f.items, [])
        self.assertIn("still used by a chat", f.detail)

    def test_a_new_entry_and_an_entry_with_no_file_name_stored_are_skipped(self):
        self.att(created_days=0)
        self.att(blob=None)
        self.assertEqual(self.run_kind(cleaner.LIBRARY_MISSING).items, [])

    def test_the_item_never_carries_a_path(self):
        self.att()
        i = self.run_kind(cleaner.LIBRARY_MISSING).items[0]
        self.assertIsNone(i.path)
        self.assertNotIn(str(self.tmp), i.detail + i.label)


class TestIndexLeftovers(Base):

    def test_entries_of_a_document_with_no_file_are_found_and_of_one_with_a_file_are_not(self):
        put(self.ws / USER / "rag" / "kept.pdf")
        self.known.vector_groups = [VecGroup(None, "kept.pdf", 5, 500), VecGroup(None, "gone.pdf", 7, 700)]
        f = self.run_kind(cleaner.INDEX_LEFTOVERS)
        self.assertEqual([(i.label, i.bytes, i.files) for i in f.items], [("Search index of 'gone.pdf'", 700, 7)])
        self.assertEqual(f.safety, cleaner.SAFE)

    def test_a_project_document_is_looked_for_in_the_projects_knowledge_folder(self):
        pid = uid()
        put(self.ws / USER / "rag" / "same.pdf")                          # a global file of the same name does not count
        self.known.vector_groups = [VecGroup(pid, "same.pdf", 3, 30)]
        self.assertEqual(len(self.run_kind(cleaner.INDEX_LEFTOVERS).items), 1)
        put(self.ws / USER / "projects" / pid / "knowledge" / "same.pdf")
        self.assertEqual(self.run_kind(cleaner.INDEX_LEFTOVERS).items, [])

    def test_no_index_means_nothing_to_report(self):
        self.assertEqual(self.run_kind(cleaner.INDEX_LEFTOVERS).items, [])

    def test_the_item_is_not_held_back_by_the_age_guard(self):
        self.known.vector_groups = [VecGroup(None, "gone.pdf", 1, 10)]
        self.assertEqual(len(self.run_kind(cleaner.INDEX_LEFTOVERS, min_age=10 ** 6).items), 1)


class TestProjectLeftovers(Base):

    def test_the_folder_of_a_project_that_is_gone_needs_a_look(self):
        pid = uid()
        put(self.ws / USER / "projects" / pid / "notes.md", 50)
        f = self.run_kind(cleaner.PROJECT_LEFTOVERS)
        self.assertEqual((len(f.items), f.bytes, f.safety), (1, 50, cleaner.REVIEW))

    def test_a_project_that_exists_or_that_something_names_is_not_listed(self):
        a, b = uid(), uid()
        put(self.ws / USER / "projects" / a / "x")
        put(self.ws / USER / "projects" / b / "x")
        self.known.project_ids.add(a)
        self.known.used_project_ids.add(b)                                  # a chat, a daemon or a library entry names it
        self.assertEqual(self.run_kind(cleaner.PROJECT_LEFTOVERS).items, [])

    def test_other_names_and_recent_changes_are_skipped(self):
        put(self.ws / USER / "projects" / "my-project" / "x")
        put(self.ws / USER / "projects" / uid() / "x", age_days=0)
        self.assertEqual(self.run_kind(cleaner.PROJECT_LEFTOVERS).items, [])


class TestChatsOffered(Base):

    def kinds(self):
        return {k: [i.ref["conversation_id"] for i in self.run_kind(k).items] for k in cleaner.CONVERSATION_KINDS}

    def test_a_chat_with_no_message_from_the_user_is_offered_as_never_used(self):
        cid = self.chat(with_message=False, created_days=30)
        self.assertEqual(self.kinds()[cleaner.EMPTY_CONVERSATIONS], [cid])

    def test_a_chat_that_has_a_user_message_is_not_empty(self):
        self.chat(with_message=True, created_days=30, updated_days=30)
        self.assertEqual(self.kinds()[cleaner.EMPTY_CONVERSATIONS], [])

    def test_a_chat_with_no_record_at_all_is_empty(self):
        cid = uid()
        self.known.conversations.append(ConvInfo(cid, "x", None, NOW - 30 * DAY, NOW - 30 * DAY))
        self.assertEqual(self.kinds()[cleaner.EMPTY_CONVERSATIONS], [cid])

    def test_a_young_empty_chat_is_left_for_now(self):
        self.chat(with_message=False, created_days=2, updated_days=2)
        self.assertEqual(self.kinds()[cleaner.EMPTY_CONVERSATIONS], [])

    def test_a_chat_where_every_run_failed_is_offered(self):
        cid = self.chat(created_days=30, updated_days=30)
        self.known.run_statuses[cid] = ["failed", "cancelled"]
        self.known.newest_run[cid] = NOW - 30 * DAY
        self.assertEqual(self.kinds()[cleaner.FAILED_CONVERSATIONS], [cid])

    def test_one_success_makes_a_chat_not_failed(self):
        cid = self.chat(created_days=30, updated_days=30)
        self.known.run_statuses[cid] = ["failed", "success"]
        self.known.newest_run[cid] = NOW - 30 * DAY
        self.assertEqual(self.kinds()[cleaner.FAILED_CONVERSATIONS], [])

    def test_a_chat_with_no_runs_is_not_failed(self):
        self.chat(created_days=30, updated_days=30)
        self.assertEqual(self.kinds()[cleaner.FAILED_CONVERSATIONS], [])

    def test_a_chat_untouched_for_a_long_time_is_offered_and_a_recent_one_is_not(self):
        old = self.chat(title="Old", created_days=400, updated_days=300)
        self.chat(title="Recent", created_days=400, updated_days=20)
        self.assertEqual(self.kinds()[cleaner.IDLE_CONVERSATIONS], [old])

    def test_a_chat_is_offered_under_one_kind_only(self):
        e = self.chat(with_message=False, created_days=400, updated_days=400)
        k = self.chat(created_days=400, updated_days=400)
        self.known.run_statuses[k] = ["failed"]
        self.known.newest_run[k] = NOW - 400 * DAY
        got = self.kinds()
        self.assertEqual((got[cleaner.EMPTY_CONVERSATIONS], got[cleaner.FAILED_CONVERSATIONS], got[cleaner.IDLE_CONVERSATIONS]), ([e], [k], []))

    def test_a_chat_that_memory_refers_to_is_never_offered_and_the_row_says_so(self):
        cid = self.chat(with_message=False, created_days=400, updated_days=400)
        self.known.memory_refs.add(cid)
        f = self.run_kind(cleaner.EMPTY_CONVERSATIONS)
        self.assertEqual(f.items, [])
        self.assertIn("memory refers to", f.detail)

    def test_a_chat_with_a_run_in_progress_is_never_offered(self):
        cid = self.chat(with_message=False, created_days=400, updated_days=400)
        self.known.busy_ids.add(cid)
        self.assertEqual(self.kinds()[cleaner.EMPTY_CONVERSATIONS], [])

    def test_a_chat_changed_in_the_last_hour_is_not_offered(self):
        self.chat(with_message=False, created_days=400, updated_days=0.01)
        self.assertEqual(self.kinds()[cleaner.EMPTY_CONVERSATIONS], [])

    def test_the_item_names_the_chat_and_carries_its_size_and_no_path(self):
        cid = self.chat(title="Weekly report", with_message=False, created_days=30)
        put(self.ws / USER / "conversations" / cid / "out.txt", 40, age_days=30)
        i = self.run_kind(cleaner.EMPTY_CONVERSATIONS).items[0]
        self.assertEqual((i.label, i.ref["conversation_id"]), ("Weekly report", cid))
        self.assertGreaterEqual(i.bytes, 40)
        self.assertIn("never used", i.detail)
        self.assertNotIn(str(self.tmp), i.detail)

    def test_an_untitled_chat_gets_a_plain_name(self):
        self.chat(title=None, with_message=False, created_days=30)
        self.assertEqual(self.run_kind(cleaner.EMPTY_CONVERSATIONS).items[0].label, "Untitled chat")

    def test_the_rows_are_review_rows_in_the_conversations_category(self):
        for k in cleaner.CONVERSATION_KINDS:
            f = self.run_kind(k)
            self.assertEqual((f.safety, f.category, f.ticked_by_default), (cleaner.REVIEW, cleaner.CATEGORY_CONVERSATIONS, False))

    def test_the_days_are_settings(self):
        self.chat(with_message=False, created_days=30)
        with patch("config.settings.CLEANUP_EMPTY_CHAT_DAYS", 60):
            self.assertEqual(self.run_kind(cleaner.EMPTY_CONVERSATIONS).items, [])

    def test_a_project_chats_record_and_working_folder_are_measured(self):
        pid = uid()
        cid = uid()
        self.known.conversations.append(ConvInfo(cid, "P chat", pid, NOW - 30 * DAY, NOW - 30 * DAY))
        put(self.ws / USER / "projects" / pid / "conversations" / cid / "w.txt", 25, 30)
        put(self.tr / USER / "projects" / pid / "conversations" / cid / "0001.jsonl", 15, 30)
        i = self.run_kind(cleaner.EMPTY_CONVERSATIONS).items[0]
        self.assertEqual(i.bytes, 40)

    def test_a_walk_over_budget_says_so(self):
        for _ in range(20):
            self.chat(with_message=False, created_days=30)
        out = cleaner.scan_blocking(self.roots, self.known, [cleaner.EMPTY_CONVERSATIONS], usage.Budget(5, 30), NOW, 60)
        self.assertTrue(out[0].truncated)


class TestChatFiles(Base):

    def test_old_working_files_are_offered_per_chat_and_need_a_check(self):
        cid = self.chat(created_days=100, updated_days=100)
        put(self.ws / USER / "conversations" / cid / "report.txt", 60, 100)
        f = self.run_kind(cleaner.SCRATCH_FILES)
        self.assertEqual(([i.label for i in f.items], [i.bytes for i in f.items], f.safety), (["A chat"], [60], cleaner.CHECK_FIRST))

    def test_recent_working_files_and_a_project_link_alone_are_not(self):
        cid = self.chat(created_days=100, updated_days=100)
        put(self.ws / USER / "conversations" / cid / "new.txt", 60, 5)
        cid2 = self.chat(created_days=100, updated_days=100)
        put(self.ws / USER / "conversations" / cid2 / ".project_link", 30, 100)
        self.assertEqual(self.run_kind(cleaner.SCRATCH_FILES).items, [])

    def test_a_chat_with_a_run_in_progress_is_skipped(self):
        cid = self.chat(created_days=100, updated_days=100)
        put(self.ws / USER / "conversations" / cid / "r.txt", 60, 100)
        self.known.busy_ids.add(cid)
        self.assertEqual(self.run_kind(cleaner.SCRATCH_FILES).items, [])

    def test_old_restore_points_are_offered_in_their_own_category(self):
        cid = self.chat(created_days=100, updated_days=100)
        put(self.tr / USER / "conversations" / cid / "restore" / "p1" / "blob", 70, 100)
        f = self.run_kind(cleaner.RESTORE_POINTS)
        self.assertEqual(([i.bytes for i in f.items], f.category, f.safety), ([70], cleaner.CATEGORY_RESTORE, cleaner.CHECK_FIRST))

    def test_the_chat_record_itself_is_never_counted_as_a_restore_point(self):
        cid = self.chat(created_days=100, updated_days=100)
        self.assertEqual(self.run_kind(cleaner.RESTORE_POINTS).items, [])

    def test_the_days_are_a_setting(self):
        cid = self.chat(created_days=100, updated_days=100)
        put(self.ws / USER / "conversations" / cid / "r.txt", 60, 100)
        with patch("config.settings.CLEANUP_SCRATCH_DAYS", 365):
            self.assertEqual(self.run_kind(cleaner.SCRATCH_FILES).items, [])

    def test_the_item_carries_the_folders_for_the_run_but_not_to_the_client(self):
        cid = self.chat(created_days=100, updated_days=100)
        put(self.ws / USER / "conversations" / cid / "r.txt", 60, 100)
        f = self.run_kind(cleaner.SCRATCH_FILES)
        self.assertTrue(f.items[0].ref["dirs"])
        shown, _ = cleaner.preview_items(f)
        self.assertNotIn(str(self.tmp), str(shown))


class TestDatabaseSpace(Base):

    def test_free_space_inside_a_sqlite_file_is_measured_and_offered_when_large_enough(self):
        db = self.dbdir / "eva.db"
        con = sqlite3.connect(db)
        con.execute("create table t (x blob)")
        con.executemany("insert into t values (?)", [(b"x" * 100000,) for _ in range(120)])
        con.commit()
        con.execute("delete from t")
        con.commit()
        con.close()
        reclaim = cleaner.database_reclaim_bytes(self.roots)
        self.assertGreater(reclaim, 5 * 1024 * 1024)
        self.known.db_reclaim_bytes = reclaim
        f = self.run_kind(cleaner.DATABASE_SPACE)
        self.assertEqual((len(f.items), f.items[0].bytes, f.action_override, f.safety), (1, reclaim, cleaner.COMPACT, cleaner.SAFE))
        self.assertFalse(f.ticked_by_default)                                # optional: never ticked for the user

    def test_a_small_amount_is_not_offered(self):
        self.known.db_reclaim_bytes = 1024
        self.assertEqual(self.run_kind(cleaner.DATABASE_SPACE).items, [])

    def test_not_a_sqlite_file_means_nothing_to_offer(self):
        self.assertIsNone(cleaner.database_reclaim_bytes(Roots(self.ws, self.tr, self.dbdir, None)))
        self.assertIsNone(cleaner.database_reclaim_bytes(Roots(self.ws, self.tr, self.dbdir, self.dbdir / "missing.db")))
        self.known.db_reclaim_bytes = None
        self.assertEqual(self.run_kind(cleaner.DATABASE_SPACE).items, [])

    def test_the_row_action_is_compact(self):
        f = Finding(cleaner.DATABASE_SPACE, "database", "t", "d", cleaner.SAFE, [Item(None, 9, 0, 0.0, "db", {"compact": True})], action_override=cleaner.COMPACT)
        self.assertEqual(cleaner.row_action(f), (cleaner.COMPACT, 0, 0))
        self.assertEqual(cleaner.item_action(cleaner.DATABASE_SPACE, 10 ** 12), cleaner.COMPACT)


class TestRowModel(Base):

    def test_only_a_safe_orphan_is_ticked_for_the_user(self):
        mk = lambda safety, cat: Finding("k", cat, "t", "d", safety)           # noqa: E731
        self.assertTrue(mk(cleaner.SAFE, cleaner.CATEGORY_ORPHANS).ticked_by_default)
        for safety, cat in ((cleaner.CHECK_FIRST, cleaner.CATEGORY_ORPHANS), (cleaner.REVIEW, cleaner.CATEGORY_ORPHANS),
                            (cleaner.SAFE, cleaner.CATEGORY_CONVERSATIONS), (cleaner.SAFE, cleaner.CATEGORY_DATABASE)):
            self.assertFalse(mk(safety, cat).ticked_by_default)

    def test_item_ids_are_stable_distinct_and_hide_the_path(self):
        a, b = Item(pathlib.Path("/x/a"), 1), Item(pathlib.Path("/x/b"), 1)
        self.assertEqual(a.id, Item(pathlib.Path("/x/a"), 5).id)
        self.assertNotEqual(a.id, b.id)
        self.assertNotIn("x", a.id.replace("a", "").replace("b", "").replace("c", "") or "")      # a hash, not the path
        r1, r2 = Item(None, 0, ref={"conversation_id": "c1"}), Item(None, 0, ref={"conversation_id": "c2"})
        self.assertNotEqual(r1.id, r2.id)
        self.assertEqual(r1.id, Item(None, 9, ref={"conversation_id": "c1"}).id)

    def test_every_kind_has_one_category_and_a_scanner(self):
        self.assertEqual(set(cleaner.ALL_KINDS), set(cleaner._SCANNERS))
        self.assertEqual(len(cleaner.ALL_KINDS), len(set(cleaner.ALL_KINDS)))
        for kind in cleaner.ALL_KINDS:
            self.assertIn(cleaner.CATEGORY_OF[kind], cleaner.CATEGORIES)

    def test_kinds_for_categories_and_kinds(self):
        self.assertEqual(cleaner.kinds_for(None), cleaner.ALL_KINDS)
        self.assertEqual(cleaner.kinds_for(["database"]), (cleaner.DATABASE_SPACE,))
        self.assertEqual(cleaner.kinds_for(["orphans"]), cleaner.ORPHAN_KINDS)
        self.assertEqual(cleaner.kinds_for(kinds=[cleaner.TEMP_LEFTOVERS, "nonsense"]), (cleaner.TEMP_LEFTOVERS,))

    def test_the_preview_is_biggest_first_capped_and_says_when_it_is_cut(self):
        items = [Item(pathlib.Path(f"/x/{i}"), i, 1, 1.0, f"item {i}") for i in range(250)]
        f = Finding("k", "orphans", "t", "d", cleaner.SAFE, items)
        shown, cut = cleaner.preview_items(f)
        self.assertEqual((len(shown), cut, shown[0]["bytes"]), (200, True, 249))
        shown2, cut2 = cleaner.preview_items(Finding("k", "orphans", "t", "d", cleaner.SAFE, items[:3]))
        self.assertEqual((len(shown2), cut2), (3, False))

    def test_a_scanner_run_twice_gives_the_same_item_ids(self):
        put(self.ws / USER / "conversations" / uid() / "a.txt")
        a = [i.id for i in self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items]
        b = [i.id for i in self.run_kind(cleaner.CONVERSATION_LEFTOVERS).items]
        self.assertEqual(a, b)
        self.assertTrue(a)

    def test_the_big_item_rule_applies_to_chats_too(self):
        mb = 1024 * 1024
        self.assertEqual(cleaner.item_action(cleaner.EMPTY_CONVERSATIONS, 5 * mb, 100), cleaner.TRASH)
        self.assertEqual(cleaner.item_action(cleaner.EMPTY_CONVERSATIONS, 500 * mb, 100), cleaner.DELETE)
        for kind in (cleaner.INDEX_LEFTOVERS, cleaner.LIBRARY_MISSING, cleaner.SCRATCH_FILES, cleaner.RESTORE_POINTS):
            self.assertEqual(cleaner.item_action(kind, 1, 100), cleaner.DELETE)


if __name__ == "__main__":
    unittest.main()
