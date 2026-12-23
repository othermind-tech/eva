"""
A checked copy of the database before a migration changes it (2026-12-14; needed for a packaged install, where an update arrives by itself):
utils/db_backup.py, called from main.py before `alembic upgrade head`.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from utils import db_backup as bk

BACKEND = pathlib.Path(__file__).resolve().parent.parent


def make_db(folder, revision="0030", rows=3, name="eva.db"):
    path = os.path.join(folder, name)
    con = sqlite3.connect(path)
    con.execute("create table notes (id integer primary key, body text)")
    con.executemany("insert into notes(body) values (?)", [(f"row {i}",) for i in range(rows)])
    if revision is not None:
        con.execute("create table alembic_version (version_num text)")
        con.execute("insert into alembic_version values (?)", (revision,))
    con.commit()
    con.close()
    return path


def url_of(path):
    return "sqlite+aiosqlite:///" + path.replace("\\", "/")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="eva_bk_")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.db = make_db(self.dir)
        self.url = url_of(self.db)

    def copies(self):
        return bk.list_backups(pathlib.Path(self.dir) / "backups")


class TestTheCopy(Base):

    def test_a_database_behind_the_head_is_copied_and_the_copy_is_the_same(self):
        out = bk.backup_before_migration(self.url, head="0031")
        self.assertEqual((out["state"], out["from"], out["to"]), ("backed_up", "0030", "0031"))
        [copy] = self.copies()
        self.assertIn("pre-0030-to-0031", copy.name)
        con = sqlite3.connect(str(copy))
        self.assertEqual(con.execute("select count(*) from notes").fetchone()[0], 3)
        self.assertEqual(con.execute("select version_num from alembic_version").fetchone()[0], "0030")
        con.close()

    def test_a_database_at_the_head_is_left_alone(self):
        out = bk.backup_before_migration(self.url, head="0030")
        self.assertEqual(out["state"], "up_to_date")
        self.assertFalse((pathlib.Path(self.dir) / "backups").exists())

    def test_a_database_with_tables_but_no_revision_is_copied(self):
        legacy = make_db(self.dir, revision=None, name="old.db")
        out = bk.backup_before_migration(url_of(legacy), head="0031")
        self.assertEqual((out["state"], out["from"]), ("backed_up", None))
        self.assertIn("pre-none-to-0031", self.copies()[0].name)

    def test_nothing_to_copy_when_there_is_no_database_or_it_is_empty(self):
        self.assertEqual(bk.backup_before_migration(url_of(os.path.join(self.dir, "missing.db")), head="x")["state"], "nothing_to_do")
        open(os.path.join(self.dir, "zero.db"), "w").close()
        self.assertEqual(bk.backup_before_migration(url_of(os.path.join(self.dir, "zero.db")), head="x")["state"], "nothing_to_do")
        sqlite3.connect(os.path.join(self.dir, "blank.db")).close()
        self.assertEqual(bk.backup_before_migration(url_of(os.path.join(self.dir, "blank.db")), head="x")["state"], "nothing_to_do")

    def test_another_kind_of_database_is_skipped(self):
        out = bk.backup_before_migration("postgresql+asyncpg://u:p@localhost/eva", head="x")
        self.assertEqual(out["state"], "skipped")

    def test_the_setting_turns_it_off(self):
        with patch("config.settings.DB_MIGRATION_BACKUP", False):
            self.assertEqual(bk.backup_before_migration(self.url, head="0031")["state"], "skipped")
        self.assertEqual(self.copies(), [])

    def test_only_the_newest_copies_are_kept(self):
        with patch("config.settings.DB_MIGRATION_BACKUPS_KEEP", 2):
            for head in ("0031", "0032", "0033", "0034"):
                bk.backup_before_migration(self.url, head=head)
                os.utime(self.copies()[-1], None)
        names = [c.name for c in self.copies()]
        self.assertEqual(len(names), 2)
        self.assertTrue(any("0034" in n for n in names) and any("0033" in n for n in names))

    def test_too_little_free_disk_skips_the_copy_and_says_so(self):
        with patch("shutil.disk_usage", return_value=shutil._ntuple_diskusage(100, 99, 1)):
            out = bk.backup_before_migration(self.url, head="0031")
        self.assertEqual((out["state"], out["why"]), ("skipped", "not enough free disk space"))
        self.assertEqual(self.copies(), [])

    def test_a_failure_never_raises_and_leaves_no_half_copy(self):
        with patch.object(bk, "_copy_and_check", side_effect=RuntimeError("the copy failed its integrity check")):
            out = bk.backup_before_migration(self.url, head="0031")
        self.assertEqual(out["state"], "failed")
        self.assertEqual(self.copies(), [])
        bad = os.path.join(self.dir, "bad.db")
        with open(bad, "wb") as f:
            f.write(b"this is not a database" * 50)
        self.assertEqual(bk.backup_before_migration(url_of(bad), head="0031")["state"], "failed")

    def test_the_copy_is_consistent_while_the_database_is_in_use(self):
        con = sqlite3.connect(self.db)
        con.execute("pragma journal_mode=wal")
        con.execute("insert into notes(body) values ('in the wal')")
        con.commit()                                                           # not yet in the main file: only in the -wal
        out = bk.backup_before_migration(self.url, head="0031")
        con.close()
        self.assertEqual(out["state"], "backed_up")
        check = sqlite3.connect(str(self.copies()[0]))
        self.assertEqual(check.execute("select count(*) from notes").fetchone()[0], 4)
        check.close()


class TestTheCheck(Base):

    def test_a_copy_missing_a_table_or_damaged_is_refused(self):
        good = pathlib.Path(self.dir) / "good.bak"
        shutil.copy2(self.db, good)
        bk._verify(good, ["alembic_version", "notes"])                         # the same tables: fine
        with self.assertRaisesRegex(RuntimeError, "different tables"):
            bk._verify(good, ["alembic_version", "notes", "more"])
        bad = pathlib.Path(self.dir) / "bad.bak"
        bad.write_bytes(b"x" * 4096)
        with self.assertRaises(Exception):
            bk._verify(bad, ["notes"])

    def test_a_copy_that_opens_but_is_damaged_inside_is_refused(self):
        big = make_db(self.dir, rows=3000, name="big.db")
        con = sqlite3.connect(big)
        con.execute("create index notes_body on notes(body)")
        con.commit()
        con.close()
        damaged = pathlib.Path(self.dir) / "damaged.bak"
        shutil.copy2(big, damaged)
        raw = bytearray(damaged.read_bytes())
        for page in range(2, len(raw) // 4096 - 1):                       # scribble over the inside of the data pages, never page 1
            raw[page * 4096 + 40: page * 4096 + 200] = b"\xff" * 160
        damaged.write_bytes(bytes(raw))
        tables = sorted(r[0] for r in sqlite3.connect(big).execute("select name from sqlite_master where type='table'"))
        with self.assertRaises(Exception):
            bk._verify(damaged, tables)


class TestRestore(Base):

    def test_a_copy_can_be_put_back_and_the_current_file_is_kept(self):
        bk.backup_before_migration(self.url, head="0031")
        con = sqlite3.connect(self.db)
        con.execute("delete from notes")
        con.commit()
        con.close()
        with patch("config.settings.DATABASE_URL", self.url), patch("utils.instance_lock.acquire", return_value=object()):
            written = bk.restore(str(self.copies()[0]), self.url)
        con = sqlite3.connect(written)
        self.assertEqual(con.execute("select count(*) from notes").fetchone()[0], 3)
        con.close()
        self.assertTrue(os.path.exists(self.db + ".before-restore"))

    def test_a_missing_or_damaged_copy_is_refused(self):
        with self.assertRaises(FileNotFoundError):
            bk.restore(os.path.join(self.dir, "nope.bak"), self.url)
        bad = os.path.join(self.dir, "bad.bak")
        with open(bad, "wb") as f:
            f.write(b"junk" * 500)
        with self.assertRaises(Exception):
            bk.restore(bad, self.url)


class TestWiring(unittest.TestCase):

    def test_main_copies_before_it_migrates(self):
        src = (BACKEND / "main.py").read_text(encoding="utf-8")
        self.assertRegex(src, re.compile(r"_backup_before_migration.*?_run_alembic_upgrade\)", re.S))
        self.assertLess(src.index("_backup_before_migration, _db_url"), src.index("to_thread(_run_alembic_upgrade)"))

    def test_the_head_comes_from_the_real_migrations(self):
        self.assertRegex(bk._head_revision() or "", r"^\d{4}")


if __name__ == "__main__":
    unittest.main()
