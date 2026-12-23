"""
P-21: the cleaner's trash (core/storage/trash.py).

  1. a move to the trash is all or nothing, keeps what a restore needs, and is scoped to one user
  2. a restore never overwrites, never goes outside EVA's own roots, and is all or nothing
  3. an item can be removed at once, the whole trash can be emptied, and an id cannot reach outside the trash
  4. the purge removes only what has expired, remembers its result, and the cleaner's log is capped and never holds a path
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import stat
import tempfile
import time
import unittest
from unittest.mock import patch

from core.storage import trash

DAY = 86400


class Base(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-trash-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.trash_dir = self.tmp / "trash"
        self.src = self.tmp / "src"
        self.src.mkdir()
        p = patch("config.settings.TRASH_DIR", str(self.trash_dir))
        p.start()
        self.addCleanup(p.stop)

    def make(self, name="folder", files=("a.txt", "sub/b.txt"), size=10):
        d = self.src / name
        for f in files:
            fp = d / f
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(b"x" * size)
        return d


class TestAdd(Base):

    def test_a_folder_is_moved_and_described(self):
        d = self.make()
        e = trash.add("u1", "conversation_leftovers", "Leftover of a deleted chat", [d], {"k": "v"}, now=1000.0)
        self.assertFalse(d.exists())
        self.assertEqual((e.bytes, e.files, e.kind, e.title, e.extra), (20, 2, "conversation_leftovers", "Leftover of a deleted chat", {"k": "v"}))
        self.assertEqual(e.expires_at, 1000.0 + 7 * DAY)
        self.assertEqual(trash.get("u1", e.id).moves[0]["original"], str(d))

    def test_a_file_and_several_sources_in_one_item(self):
        d, f = self.make("a"), self.src / "one.bin"
        f.write_bytes(b"y" * 5)
        e = trash.add("u1", "k", "t", [d, f])
        self.assertEqual((e.bytes, e.files, len(e.moves)), (25, 3, 2))
        self.assertFalse(f.exists())

    def test_the_time_is_a_setting_and_can_be_given(self):
        with patch("config.settings.CLEANUP_TRASH_DAYS", 3):
            e = trash.add("u1", "k", "t", [self.make()], now=0.0)
        self.assertEqual(e.expires_at, 3 * DAY)
        e2 = trash.add("u1", "k", "t", [self.make("b")], now=0.0, days=10)
        self.assertEqual(e2.expires_at, 10 * DAY)

    def test_a_missing_source_is_left_out_and_nothing_at_all_is_an_error(self):
        e = trash.add("u1", "k", "t", [self.make(), self.src / "gone"])
        self.assertEqual(len(e.moves), 1)
        with self.assertRaises(trash.TrashError) as cm:
            trash.add("u1", "k", "t", [self.src / "gone"])
        self.assertEqual(cm.exception.code, "nothing_to_move")

    def test_an_item_with_nothing_to_move_is_allowed_when_asked(self):
        e = trash.add("u1", "conversation", "Untitled chat", [], {"conversation": {"id": "c"}}, allow_empty=True)
        self.assertEqual((e.moves, e.bytes), ([], 0))

    def test_a_failure_part_way_puts_back_what_was_moved_and_leaves_no_item(self):
        a, b = self.make("a"), self.make("b")
        real = shutil.move
        calls = []

        def flaky(src, dst, *args, **kw):
            calls.append(src)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(src, dst, *args, **kw)
        with patch("core.storage.trash.shutil.move", side_effect=flaky):
            with self.assertRaises(trash.TrashError) as cm:
                trash.add("u1", "k", "t", [a, b])
        self.assertEqual(cm.exception.code, "move_failed")
        self.assertTrue(a.exists() and b.exists())
        self.assertTrue((a / "a.txt").exists())
        self.assertEqual(trash.list_entries("u1"), [])

    def test_items_are_listed_newest_first_and_per_user(self):
        e1 = trash.add("u1", "k", "old", [self.make("a")], now=100.0)
        e2 = trash.add("u1", "k", "new", [self.make("b")], now=200.0)
        trash.add("u2", "k", "theirs", [self.make("c")], now=300.0)
        self.assertEqual([e.id for e in trash.list_entries("u1")], [e2.id, e1.id])
        self.assertEqual([e.title for e in trash.list_entries("u2")], ["theirs"])
        self.assertEqual(trash.total_bytes("u1"), 40)

    def test_another_users_item_cannot_be_read_or_removed(self):
        e = trash.add("u1", "k", "t", [self.make()])
        with self.assertRaises(trash.NotFound):
            trash.get("u2", e.id)
        with self.assertRaises(trash.NotFound):
            trash.remove("u2", e.id)


    def test_an_item_whose_details_name_another_user_is_not_readable(self):
        e = trash.add('u1', 'k', 't', [self.make()])
        meta_path = trash.user_dir('u1') / e.id / 'meta.json'
        meta = json.loads(meta_path.read_text())
        meta['user_id'] = 'u2'
        meta_path.write_text(json.dumps(meta))
        with self.assertRaises(trash.NotFound):
            trash.get('u1', e.id)


class TestRestore(Base):

    def test_an_item_goes_back_where_it_came_from(self):
        d = self.make()
        e = trash.add("u1", "k", "t", [d])
        trash.restore("u1", e.id, [self.src])
        self.assertTrue((d / "sub" / "b.txt").exists())
        self.assertEqual(trash.list_entries("u1"), [])

    def test_restore_never_overwrites(self):
        d = self.make()
        e = trash.add("u1", "k", "t", [d])
        d.mkdir()
        (d / "new.txt").write_text("keep me")
        with self.assertRaises(trash.Conflict):
            trash.restore("u1", e.id, [self.src])
        self.assertEqual((d / "new.txt").read_text(), "keep me")
        self.assertEqual(len(trash.list_entries("u1")), 1)             # still in the trash

    def test_it_never_goes_outside_the_allowed_roots(self):
        d = self.make()
        e = trash.add("u1", "k", "t", [d])
        other = self.tmp / "elsewhere"
        other.mkdir()
        with self.assertRaises(trash.TrashError) as cm:
            trash.restore("u1", e.id, [other])
        self.assertEqual(cm.exception.code, "outside_roots")
        self.assertFalse(d.exists())

    def test_a_changed_original_path_in_the_details_cannot_escape(self):
        d = self.make()
        e = trash.add("u1", "k", "t", [d])
        meta_path = trash.user_dir("u1") / e.id / "meta.json"
        meta = json.loads(meta_path.read_text())
        meta["moves"][0]["original"] = str(self.tmp / "evil" / "x")
        meta_path.write_text(json.dumps(meta))
        with self.assertRaises(trash.TrashError):
            trash.restore("u1", e.id, [self.src])
        self.assertFalse((self.tmp / "evil").exists())

    def test_a_restore_that_fails_part_way_is_undone(self):
        a, b = self.make("a"), self.make("b")
        e = trash.add("u1", "k", "t", [a, b])
        real = shutil.move
        n = {"c": 0}

        def flaky(src, dst, *args, **kw):
            n["c"] += 1
            if n["c"] == 2:
                raise OSError("locked")
            return real(src, dst, *args, **kw)
        with patch("core.storage.trash.shutil.move", side_effect=flaky):
            with self.assertRaises(trash.TrashError) as cm:
                trash.restore("u1", e.id, [self.src])
        self.assertEqual(cm.exception.code, "restore_failed")
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(len(trash.list_entries("u1")), 1)
        trash.restore("u1", e.id, [self.src])                          # and it still works afterwards
        self.assertTrue(a.exists() and b.exists())

    def test_a_missing_item_is_not_found(self):
        with self.assertRaises(trash.NotFound):
            trash.restore("u1", "0" * 32, [self.src])


class TestRemove(Base):

    def test_one_item_is_removed_for_good(self):
        e = trash.add("u1", "k", "t", [self.make()])
        trash.remove("u1", e.id)
        self.assertFalse((trash.user_dir("u1") / e.id).exists())
        with self.assertRaises(trash.NotFound):
            trash.get("u1", e.id)

    def test_a_read_only_file_does_not_stop_it(self):
        d = self.make()
        os.chmod(d / "a.txt", stat.S_IREAD)
        e = trash.add("u1", "k", "t", [d])
        trash.remove("u1", e.id)
        self.assertEqual(trash.list_entries("u1"), [])

    def test_the_whole_trash_is_emptied_for_one_user_only(self):
        trash.add("u1", "k", "a", [self.make("a")])
        trash.add("u1", "k", "b", [self.make("b")])
        trash.add("u2", "k", "c", [self.make("c")])
        r = trash.empty("u1")
        self.assertEqual((r["removed"], r["bytes"], r["failed"]), (2, 40, 0))
        self.assertEqual(trash.list_entries("u1"), [])
        self.assertEqual(len(trash.list_entries("u2")), 1)

    def test_an_id_that_could_reach_outside_the_trash_is_refused(self):
        outside = self.tmp / "precious"
        outside.mkdir()
        for bad in ("..", "../precious", "..\\precious", "x" * 32, "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(trash.NotFound):
                    trash.remove("u1", bad)
        self.assertTrue(outside.exists())


class TestPurge(Base):

    def test_only_what_has_expired_is_found_and_removed(self):
        old = trash.add("u1", "k", "old", [self.make("a")], now=0.0, days=7)
        new = trash.add("u1", "k", "new", [self.make("b")], now=5 * DAY, days=7)
        gone = trash.find_expired(now=8 * DAY)
        self.assertEqual([e.id for e in gone["u1"]], [old.id])
        result = trash.purge_entries("u1", gone["u1"], now=8 * DAY)
        self.assertEqual((result["items"], result["bytes"], result["failed"]), (1, 20, 0))
        self.assertEqual([e.id for e in trash.list_entries("u1")], [new.id])

    def test_nothing_expired_finds_nothing(self):
        trash.add("u1", "k", "t", [self.make()])                       # now: it has just been put there
        self.assertEqual(trash.find_expired(now=time.time() + 3 * DAY), {})
        self.assertEqual(trash.find_expired(), {})

    def test_every_users_expired_items_are_found(self):
        trash.add("u1", "k", "a", [self.make("a")], now=0.0)
        trash.add("u2", "k", "b", [self.make("b")], now=0.0)
        self.assertEqual(set(trash.find_expired(now=9 * DAY)), {"u1", "u2"})

    def test_the_last_purge_is_remembered_for_the_screen(self):
        e = trash.add("u1", "k", "t", [self.make()], now=0.0)
        self.assertIsNone(trash.last_purge("u1"))
        trash.purge_entries("u1", [e], now=123.0)
        self.assertEqual(trash.last_purge("u1"), {"at": 123.0, "items": 1, "bytes": 20, "failed": 0})

    def test_an_item_that_cannot_be_removed_is_counted_as_failed_and_stays(self):
        e = trash.add("u1", "k", "t", [self.make()], now=0.0)
        with patch("core.storage.trash.remove_path", side_effect=OSError("in use")):
            result = trash.purge_entries("u1", [e])
        self.assertEqual((result["items"], result["failed"]), (0, 1))
        self.assertEqual(len(trash.list_entries("u1")), 1)

    def test_a_damaged_item_is_skipped_and_the_rest_still_listed(self):
        good = trash.add("u1", "k", "t", [self.make()], now=0.0)
        bad = trash.user_dir("u1") / ("f" * 32)
        bad.mkdir()
        (bad / "meta.json").write_text("not json")
        self.assertEqual([e.id for e in trash.list_entries("u1")], [good.id])
        self.assertEqual(list(trash.find_expired(now=99 * DAY)), ["u1"])


class TestLog(Base):

    def test_lines_are_kept_per_user_newest_first_without_a_path(self):
        trash.log("u1", "trashed", "conversation_leftovers", bytes=5, files=1, now=1.0)
        trash.log("u2", "deleted", "temp_leftovers", bytes=9, now=2.0)
        trash.log("u1", "restored", "conversation_leftovers", bytes=5, now=3.0)
        lines = trash.read_log("u1")
        self.assertEqual([(l["action"], l["at"]) for l in lines], [("restored", 3.0), ("trashed", 1.0)])
        self.assertNotIn("user_id", lines[0])
        self.assertNotIn(str(self.tmp), (self.trash_dir / "cleanup_log.jsonl").read_text())

    def test_the_log_is_capped(self):
        with patch("config.settings.CLEANUP_LOG_MAX_ENTRIES", 20):
            for i in range(80):
                trash.log("u1", "trashed", "k", bytes=i, now=float(i))
        n = len((self.trash_dir / "cleanup_log.jsonl").read_text().splitlines())
        self.assertLessEqual(n, 40)
        self.assertEqual(trash.read_log("u1", 1)[0]["bytes"], 79)       # the newest is always kept

    def test_a_log_that_cannot_be_written_never_raises(self):
        with patch("builtins.open", side_effect=OSError("read-only")):
            trash.log("u1", "trashed", "k")

    def test_the_limit_on_how_many_lines_are_read(self):
        for i in range(10):
            trash.log("u1", "trashed", "k", bytes=i, now=float(i))
        self.assertEqual(len(trash.read_log("u1", 3)), 3)

    def test_a_note_is_cut_short(self):
        trash.log("u1", "trashed", "k", note="x" * 1000)
        self.assertLessEqual(len(trash.read_log("u1")[0]["note"]), 200)


if __name__ == "__main__":
    unittest.main()
