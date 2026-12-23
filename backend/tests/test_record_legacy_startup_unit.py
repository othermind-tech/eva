# tests/test_record_legacy_startup_unit.py
"""
TR-07 phase 3, the release steps: the gated startup conversion (core/record/legacy_startup.py) and migration 0023.

  * the order     convert every conversation, verify, back the database file up, check the backup, drop the tables: in that
                  order and never otherwise
  * the gates     one conversation that fails to verify, a failed backup, an exception, a database that is not SQLite: nothing is
                  dropped and the reason is returned; a failed conversation cannot be written into until it converts
  * afterwards    the next start finds nothing to do; an empty old table set is simply dropped; the rest of the database is untouched
  * the wiring    main.py runs the step after the migrations
  * migration 0023 drops the tables only when they hold no rows, never touches a database that still has rows, downgrades

Run with:
    pytest tests/test_record_legacy_startup_unit.py -v
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.record import legacy_conversion as lc, legacy_startup as ls
from core.record import view
from core.record.backend import StreamRef
from tests.test_record_legacy_conversion_unit import Db, _close_all

BACKEND = Path(__file__).resolve().parent.parent


def url(path):
    return "sqlite+aiosqlite:///" + str(path).replace("\\", "/")


def tables(path):
    con = sqlite3.connect(path)
    try:
        return {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    finally:
        con.close()


class StartupEnv(unittest.TestCase):
    def setUp(self):
        ls.reset_for_tests()
        self.addCleanup(ls.reset_for_tests)
        self.tmp = Path(tempfile.mkdtemp(prefix="eva-ls-"))
        self.addCleanup(_close_all)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.db = Db(self.tmp)

    def filled(self, n=2):
        ids = []
        for i in range(n):
            c = self.db.conv()
            self.db.msg(c, "user", f"question {i}")
            self.db.msg(c, "assistant", f"answer {i}")
            ids.append(c)
        self.db.con.commit()
        return ids

    def run_step(self):
        self.db.con.close()
        return ls.run_startup_conversion(url(self.db.path))

    def backups(self):
        return sorted(p for p in os.listdir(self.tmp) if ".pre-record-" in p)


class TestTheOrder(StartupEnv):
    def test_convert_back_up_then_drop(self):
        ids = self.filled(3)
        out = self.run_step()
        self.assertEqual(out["state"], "converted_and_dropped")
        self.assertEqual(out["counts"], {"converted": 3})
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"}.isdisjoint(tables(self.db.path)))
        for cid in ids:
            self.assertEqual(len(view.all_messages(StreamRef.conversation("u1", cid))), 2)

    def test_the_backup_holds_the_old_tables_with_every_row(self):
        self.filled(2)
        out = self.run_step()
        self.assertEqual(len(self.backups()), 1)
        bak = sqlite3.connect(out["backup"])
        try:
            self.assertEqual(bak.execute("select count(*) from messages").fetchone()[0], 4)
            self.assertEqual(bak.execute("pragma integrity_check").fetchone()[0], "ok")
        finally:
            bak.close()

    def test_the_rest_of_the_database_is_untouched(self):
        ids = self.filled(2)
        self.run_step()
        con = sqlite3.connect(self.db.path)
        try:
            self.assertEqual({r[0] for r in con.execute("select id from conversations")}, set(ids))
        finally:
            con.close()

    def test_the_tables_are_dropped_only_after_the_backup(self):
        self.filled(1)
        order = []
        real_backup, real_drop = ls._backup, ls._drop
        with patch.object(ls, "_backup", side_effect=lambda p: (order.append("backup"), real_backup(p))[1]), \
                patch.object(ls, "_drop", side_effect=lambda p: (order.append("drop"), real_drop(p))[1]):
            self.run_step()
        self.assertEqual(order, ["backup", "drop"])

    def test_the_next_start_finds_nothing_to_do(self):
        self.filled(1)
        self.run_step()
        again = ls.run_startup_conversion(url(self.db.path))
        self.assertEqual(again["state"], "nothing_to_do")
        self.assertEqual(len(self.backups()), 1)

    def test_orphan_messages_do_not_block_and_are_in_the_backup(self):
        self.filled(1)
        self.db.msg("no-such-conversation", "user", "orphan")
        out = self.run_step()
        self.assertEqual(out["state"], "converted_and_dropped")
        self.assertEqual(out["orphan_messages"], 1)
        bak = sqlite3.connect(out["backup"])
        try:
            self.assertEqual(bak.execute("select count(*) from messages where content='orphan'").fetchone()[0], 1)
        finally:
            bak.close()


class TestTheGates(StartupEnv):
    def test_one_conversation_that_fails_stops_the_drop_and_is_remembered(self):
        good, bad = self.filled(2)
        real = lc.convert_conversation

        def flaky(con, conv, *, dry_run):
            rep = real(con, conv, dry_run=dry_run)
            if conv["id"] == bad:
                rep.status, rep.problems = "failed", ["a message does not match"]
            return rep

        with patch.object(lc, "convert_conversation", new=flaky):
            out = self.run_step()
        self.assertEqual(out["state"], "failed")
        self.assertEqual(out["failed"], [bad])
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"} <= tables(self.db.path))
        self.assertEqual(self.backups(), [])
        self.assertTrue(ls.is_unconverted(bad))
        self.assertFalse(ls.is_unconverted(good))

    def test_the_next_start_converts_it_and_drops_the_tables(self):
        good, bad = self.filled(2)
        real = lc.convert_conversation

        def flaky(con, conv, *, dry_run):
            rep = real(con, conv, dry_run=dry_run)
            if conv["id"] == bad:
                rep.status, rep.problems = "failed", ["x"]
            return rep

        with patch.object(lc, "convert_conversation", new=flaky):
            self.run_step()
        out = ls.run_startup_conversion(url(self.db.path))
        self.assertEqual(out["state"], "converted_and_dropped")
        self.assertFalse(ls.is_unconverted(bad))

    def test_a_failed_backup_keeps_the_tables(self):
        self.filled(1)
        with patch.object(ls, "_backup", side_effect=OSError("disk full")):
            out = self.run_step()
        self.assertEqual(out["state"], "backup_failed")
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"} <= tables(self.db.path))

    def test_a_backup_that_fails_its_check_keeps_the_tables(self):
        self.filled(1)
        real = ls._count

        def lying(con, table):
            n = real(con, table)
            return n + 1 if con.execute("pragma database_list").fetchall()[0][2].endswith(".bak") else n

        with patch.object(ls, "_count", new=lying):
            out = self.run_step()
        self.assertEqual(out["state"], "backup_failed")
        self.assertIn("messages", tables(self.db.path))

    def test_an_exception_is_returned_not_raised_and_nothing_is_dropped(self):
        self.filled(1)
        with patch.object(lc, "run", side_effect=RuntimeError("boom")):
            out = self.run_step()
        self.assertEqual(out["state"], "error")
        self.assertIn("messages", tables(self.db.path))

    def test_the_drop_is_one_transaction(self):
        self.filled(1)
        self.db.con.close()
        real_connect = sqlite3.connect

        class Con:
            def __init__(self, inner):
                self.inner, self.drops = inner, 0

            def execute(self, sql, *a):
                if sql.startswith("drop table"):
                    self.drops += 1
                    if self.drops == 2:
                        raise sqlite3.OperationalError("simulated failure")
                return self.inner.execute(sql, *a)

            def close(self):
                self.inner.close()

        with patch.object(ls.sqlite3, "connect", side_effect=lambda *a, **k: Con(real_connect(*a, **k))):
            with self.assertRaises(sqlite3.OperationalError):
                ls._drop(self.db.path)
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"} <= tables(self.db.path))

    def test_a_database_that_is_not_sqlite_is_left_alone(self):
        self.assertEqual(ls.run_startup_conversion("postgresql+asyncpg://u:p@h/db")["state"], "skipped")
        self.assertEqual(ls.run_startup_conversion("sqlite+aiosqlite:///:memory:")["state"], "skipped")

    def test_no_database_file_yet(self):
        self.assertEqual(ls.run_startup_conversion(url(self.tmp / "none.db"))["state"], "nothing_to_do")


class TestEmptyAndFresh(StartupEnv):
    def test_empty_old_tables_are_just_dropped_with_no_backup(self):
        out = self.run_step()
        self.assertEqual(out["state"], "dropped_empty")
        self.assertEqual(self.backups(), [])
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"}.isdisjoint(tables(self.db.path)))

    def test_sqlite_path_reads_the_url(self):
        self.assertTrue(ls.sqlite_path("sqlite+aiosqlite:///./eva.db").endswith("eva.db"))
        self.assertEqual(ls.sqlite_path("sqlite+aiosqlite:///C:/x/eva.db"), os.path.abspath("C:/x/eva.db"))
        self.assertIsNone(ls.sqlite_path("postgresql://x"))
        self.assertIsNone(ls.sqlite_path(""))


class TestUnconvertedConversationsCannotBeWrittenInto(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        ls.reset_for_tests()
        self.addCleanup(ls.reset_for_tests)

    def test_is_unconverted_is_false_for_unknown_and_empty_ids(self):
        self.assertFalse(ls.is_unconverted(None))
        self.assertFalse(ls.is_unconverted(""))
        self.assertFalse(ls.is_unconverted("never-seen"))


class TestTheWiring(unittest.TestCase):
    def test_main_runs_the_step_after_the_migrations(self):
        src = (BACKEND / "main.py").read_text(encoding="utf-8")
        self.assertIn("run_startup_conversion", src)
        self.assertLess(src.index("_run_alembic_upgrade)"), src.index("run_startup_conversion"))


class TestMigration0023(unittest.TestCase):
    """Run alembic for real, in a subprocess, against a scratch database."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="eva-mig-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.db = self.tmp / "m.db"

    def alembic(self, *args):
        env = {k: v for k, v in os.environ.items() if k != "EVA_LOG_DIR"}
        env["DATABASE_URL"] = url(self.db)
        proc = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])

    def test_an_empty_database_loses_the_tables(self):
        self.alembic("upgrade", "0022")
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"} <= tables(self.db))
        self.alembic("upgrade", "0023")
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"}.isdisjoint(tables(self.db)))

    def test_a_database_with_rows_is_left_alone(self):
        self.alembic("upgrade", "0022")
        con = sqlite3.connect(self.db)
        con.execute("insert into conversations(id,user_id,created_at,updated_at) values ('c','u','2026-01-01','2026-01-01')")
        con.execute("insert into messages(id,conversation_id,role,content) values ('m','c','user','hello')")
        con.commit()
        con.close()
        self.alembic("upgrade", "0023")
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"} <= tables(self.db))
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(con.execute("select count(*) from messages").fetchone()[0], 1)
            self.assertEqual(con.execute("select version_num from alembic_version").fetchone()[0], "0023")
        finally:
            con.close()

    def test_the_downgrade_recreates_the_tables_empty(self):
        self.alembic("upgrade", "0023")
        self.alembic("downgrade", "0022")
        self.assertTrue({"messages", "tool_calls", "conversation_summaries"} <= tables(self.db))
        con = sqlite3.connect(self.db)
        try:
            cols = {r[1] for r in con.execute("pragma table_info(messages)")}
            self.assertTrue({"id", "conversation_id", "role", "content", "sequence"} <= cols)
        finally:
            con.close()

    def test_the_startup_step_then_finishes_what_the_migration_left(self):
        self.alembic("upgrade", "0022")
        con = sqlite3.connect(self.db)
        con.execute("insert into conversations(id,user_id,created_at,updated_at) values ('c1','u1','2026-01-01','2026-01-01')")
        con.execute("insert into messages(id,conversation_id,role,content,sequence,created_at) values ('m1','c1','user','hello',1,'2026-01-01 10:00:00')")
        con.execute("insert into messages(id,conversation_id,role,content,sequence,created_at) values ('m2','c1','assistant','hi',2,'2026-01-01 10:00:01')")
        con.commit()
        con.close()
        self.alembic("upgrade", "0023")                               # leaves the rows
        self.assertIn("messages", tables(self.db))
        out = ls.run_startup_conversion(url(self.db))                 # converts, backs up, drops
        self.assertEqual(out["state"], "converted_and_dropped")
        self.assertNotIn("messages", tables(self.db))
        self.assertEqual([m.content for m in view.all_messages(StreamRef.conversation("u1", "c1"))], ["hello", "hi"])


if __name__ == "__main__":
    unittest.main()
