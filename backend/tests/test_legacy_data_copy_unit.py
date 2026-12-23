"""
The one-time copy of the old data folder into the new one (config/legacy_data.py, 2026-12-18, P-31 option A).

The old folder is Electron's own (%APPDATA%\\EVA); the new one is the user's home folder, which an MSIX package does not redirect or remove.
Rules under test: only what EVA owns is copied; the old folder is never changed; nothing in the new folder is overwritten; a crash leaves
whole items or none and the next start tries again; an old EVA still running stops the start; any other failure leaves the process on
the old folder; the user's own eva.env is copied before the shipped one can seed the new folder.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from config import legacy_data

BACKEND = pathlib.Path(__file__).resolve().parent.parent


def _digest(root: pathlib.Path) -> dict:
    """Every file under root (but the lock note): name -> (size, sha1). To prove the old folder was not changed."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "eva.lock.json":
            out[str(p.relative_to(root))] = (p.stat().st_size, hashlib.sha1(p.read_bytes()).hexdigest())
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva_legacy_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.old, self.new = self.tmp / "old", self.tmp / "new"
        self.old.mkdir()
        legacy_data.reset_for_tests()
        self.addCleanup(legacy_data.reset_for_tests)

    def make_old(self, *, db=True, wal=False):
        if db:
            con = sqlite3.connect(self.old / "eva.db")
            if wal:
                con.execute("pragma journal_mode=wal")
            con.execute("create table alembic_version(version_num text)")
            con.execute("insert into alembic_version values ('0032')")
            con.execute("create table message(id integer primary key, body text)")
            con.executemany("insert into message(body) values (?)", [("hello",), ("world",)])
            con.commit()
            if wal:
                self.wal_conn = con                       # left open: the rows may still be only in the write-ahead log
                self.addCleanup(con.close)
            else:
                con.close()
        (self.old / "eva.env").write_text("OLLAMA_HOST=http://127.0.0.1:11500\n", encoding="utf-8")
        rec = self.old / "transcripts" / "u1" / "conversations" / "c1"
        rec.mkdir(parents=True)
        (rec / "0001.jsonl").write_text('{"kind":"user"}\n', encoding="utf-8")
        (self.old / "trash").mkdir()
        (self.old / "trash" / "gone.txt").write_text("x", encoding="utf-8")
        (self.old / "tools" / "custom").mkdir(parents=True)
        (self.old / "tools" / "custom" / "mine.py").write_text("# a user tool\n", encoding="utf-8")
        # what must NOT be copied
        for rel in ("logs/server.log", "backups/eva.db.pre-x.bak", "capability/groq/models_cache.json", "runtime/executions/e.json",
                    "Cache/data_0", "Local Storage/leveldb/1.log", "eva.db.pre-record-1.bak", "blob_storage/x/y"):
            p = self.old / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("not EVA's", encoding="utf-8")

    def migrate(self):
        return legacy_data.migrate(str(self.new), str(self.old))


class TestWhatIsCopied(Base):
    def test_the_database_and_what_eva_owns_arrive(self):
        self.make_old()
        r = self.migrate()
        self.assertEqual(r["state"], "copied", r)
        con = sqlite3.connect(self.new / "eva.db")
        self.assertEqual([x[0] for x in con.execute("select body from message order by id")], ["hello", "world"])
        con.close()
        self.assertEqual((self.new / "eva.env").read_text(encoding="utf-8"), "OLLAMA_HOST=http://127.0.0.1:11500\n")
        self.assertEqual((self.new / "transcripts" / "u1" / "conversations" / "c1" / "0001.jsonl").read_text(encoding="utf-8"), '{"kind":"user"}\n')
        self.assertTrue((self.new / "trash" / "gone.txt").is_file())
        self.assertTrue((self.new / "tools" / "custom" / "mine.py").is_file())

    def test_nothing_else_is_copied(self):
        self.make_old()
        self.migrate()
        names = {p.relative_to(self.new).parts[0] for p in self.new.rglob("*")}
        self.assertEqual(names, {"eva.db", "eva.env", "transcripts", "trash", "tools", "legacy-copy.json"})

    def test_the_old_folder_is_not_changed(self):
        self.make_old()
        before = _digest(self.old)
        self.assertEqual(self.migrate()["state"], "copied")
        self.assertEqual(_digest(self.old), before)

    def test_file_dates_are_kept(self):
        # the cleaner and the expiry rules read modification times
        self.make_old()
        f = self.old / "transcripts" / "u1" / "conversations" / "c1" / "0001.jsonl"
        os.utime(f, (1_700_000_000, 1_700_000_000))
        self.migrate()
        g = self.new / "transcripts" / "u1" / "conversations" / "c1" / "0001.jsonl"
        self.assertEqual(int(g.stat().st_mtime), 1_700_000_000)

    def test_rows_still_in_the_write_ahead_log_are_copied(self):
        self.make_old(wal=True)
        self.wal_conn.execute("insert into message(body) values ('late')")
        self.wal_conn.commit()                              # in the -wal file, the connection still open
        self.assertTrue(self.migrate()["state"] == "copied")
        con = sqlite3.connect(self.new / "eva.db")
        self.assertIn("late", [x[0] for x in con.execute("select body from message")])
        con.close()

    def test_the_result_is_recorded_in_a_marker(self):
        self.make_old()
        self.migrate()
        marker = json.loads((self.new / "legacy-copy.json").read_text(encoding="utf-8"))
        self.assertEqual(marker["state"], "copied")
        self.assertEqual(marker["from"], str(self.old))
        self.assertIn("eva.db", marker["items"])
        self.assertTrue(marker["legacy_left_in_place"])


class TestWhenNotToCopy(Base):
    def test_a_second_start_does_nothing(self):
        self.make_old()
        self.migrate()
        (self.old / "eva.env").write_text("CHANGED=1\n", encoding="utf-8")
        self.assertEqual(self.migrate()["state"], "already_done")
        self.assertNotIn("CHANGED", (self.new / "eva.env").read_text(encoding="utf-8"))

    def test_a_new_folder_that_already_has_a_database_is_left_alone(self):
        self.make_old()
        self.new.mkdir()
        sqlite3.connect(self.new / "eva.db").execute("create table keep(x)").connection.commit()
        r = self.migrate()
        self.assertEqual(r["state"], "new_folder_has_data")
        self.assertFalse((self.new / "transcripts").exists())
        self.assertFalse((self.new / "legacy-copy.json").exists())

    def test_nothing_in_the_new_folder_is_overwritten(self):
        self.make_old()
        self.new.mkdir()
        (self.new / "eva.env").write_text("MINE=1\n", encoding="utf-8")
        r = self.migrate()
        self.assertEqual(r["state"], "copied")
        self.assertEqual((self.new / "eva.env").read_text(encoding="utf-8"), "MINE=1\n")
        self.assertNotIn("eva.env", r["items"])

    def test_no_old_folder_no_old_database_and_the_switches(self):
        self.assertEqual(legacy_data.migrate(str(self.new), str(self.tmp / "missing"))["state"], "nothing_to_copy")
        (self.old / "Cache").mkdir()
        self.assertEqual(self.migrate()["state"], "nothing_to_copy")           # only Electron's own files
        self.assertEqual(legacy_data.migrate(None, None)["state"], "off")
        self.assertEqual(legacy_data.migrate(str(self.old), str(self.old))["state"], "same_folder")
        self.make_old()
        with patch.dict(os.environ, {"EVA_LEGACY_COPY": "0"}):
            self.assertEqual(self.migrate()["state"], "off")
        self.assertFalse(self.new.exists())

    def test_records_without_a_database_are_not_copied_alone(self):
        self.make_old(db=False)
        self.assertEqual(self.migrate()["state"], "nothing_to_copy")
        self.assertFalse((self.new / "transcripts").exists())


class TestRunningOldEva(Base):
    def test_a_running_old_eva_stops_the_start_and_nothing_is_copied(self):
        from utils.instance_lock import AlreadyRunning, acquire
        self.make_old()
        holder = acquire(self.old, wait_seconds=0)
        try:
            with patch("utils.instance_lock._held", {}):                  # as another process: this one's own lock does not count
                with self.assertRaises(AlreadyRunning):
                    self.migrate()
        finally:
            holder.release()
        self.assertFalse((self.new / "eva.db").exists())
        self.assertFalse((self.new / legacy_data.STAGING_NAME).exists())

    def test_an_old_folder_with_a_free_lock_file_is_copied(self):
        self.make_old()
        (self.old / "eva.lock").write_text("", encoding="utf-8")
        self.assertEqual(self.migrate()["state"], "copied")


class TestFailures(Base):
    def test_a_damaged_old_database_fails_and_puts_nothing_in_the_new_folder(self):
        self.make_old(db=False)
        (self.old / "eva.db").write_bytes(b"this is not a database" * 100)
        r = self.migrate()
        self.assertEqual(r["state"], "failed")
        self.assertFalse((self.new / "eva.db").exists())
        self.assertFalse((self.new / "transcripts").exists())             # whole items or none: nothing was put in place
        self.assertFalse((self.new / legacy_data.STAGING_NAME).exists())
        self.assertFalse((self.new / "legacy-copy.json").exists())

    def test_a_full_disk_fails_before_anything_is_written(self):
        self.make_old()
        with patch("config.legacy_data.shutil.disk_usage", return_value=shutil._ntuple_diskusage(10, 9, 1)):
            r = self.migrate()
        self.assertEqual(r["state"], "failed")
        self.assertIn("free disk space", r["error"])
        self.assertFalse((self.new / "transcripts").exists())

    def test_a_copy_that_does_not_match_fails(self):
        self.make_old()
        real = shutil.copytree

        def damaged(src, dst, *a, **k):
            out = real(src, dst, *a, **k)
            (pathlib.Path(dst) / "extra.txt").write_text("not in the original", encoding="utf-8")
            return out
        with patch("config.legacy_data.shutil.copytree", side_effect=damaged):
            r = self.migrate()
        self.assertEqual(r["state"], "failed")
        self.assertIn("does not match", r["error"])
        self.assertFalse((self.new / "transcripts").exists())

    def test_a_crash_while_putting_items_in_place_leaves_whole_items_and_no_database_and_the_next_start_finishes(self):
        self.make_old()
        real = os.replace
        calls = {"n": 0}

        def crash_on_db(src, dst, *a, **k):
            if str(dst).endswith("eva.db"):
                raise OSError("simulated crash before the database is in place")
            calls["n"] += 1
            return real(src, dst, *a, **k)
        with patch("config.legacy_data.os.replace", side_effect=crash_on_db):
            self.assertEqual(self.migrate()["state"], "failed")
        self.assertFalse((self.new / "eva.db").exists())
        self.assertFalse((self.new / "legacy-copy.json").exists())
        self.assertFalse((self.new / legacy_data.STAGING_NAME).exists())
        r = self.migrate()                                                 # the next start
        self.assertEqual(r["state"], "copied", r)
        self.assertTrue((self.new / "eva.db").is_file())
        self.assertTrue((self.new / "legacy-copy.json").is_file())
        self.assertEqual((self.new / "eva.env").read_text(encoding="utf-8"), "OLLAMA_HOST=http://127.0.0.1:11500\n")

    def test_a_stale_staging_folder_from_an_earlier_attempt_is_cleared(self):
        self.make_old()
        stale = self.new / legacy_data.STAGING_NAME
        stale.mkdir(parents=True)
        (stale / "eva.db").write_text("half a copy", encoding="utf-8")
        self.assertEqual(self.migrate()["state"], "copied")
        con = sqlite3.connect(self.new / "eva.db")
        self.assertEqual(con.execute("select count(*) from message").fetchone()[0], 2)
        con.close()


class TestEntryBehaviour(Base):
    def test_a_failed_copy_carries_on_with_the_old_folder_and_says_so(self):
        self.make_old(db=False)
        (self.old / "eva.db").write_bytes(b"garbage" * 100)
        env = {"EVA_CONFIG_DIR": str(self.new), "EVA_LEGACY_DATA_DIR": str(self.old), "DATABASE_URL": "sqlite+aiosqlite:///x/eva.db",
               "EVA_LOG_DIR": str(self.new / "logs")}
        with patch.dict(os.environ, env):
            with patch("utils.instance_lock._held", {}):
                r = legacy_data.ensure_data_folder()
                self.assertEqual(r["state"], "failed")
                self.assertEqual(r["using"], str(self.old))
                self.assertEqual(os.environ["EVA_CONFIG_DIR"], str(self.old))
                self.assertTrue(os.environ["DATABASE_URL"].endswith(str(self.old / "eva.db").replace("\\", "/")))
                self.assertEqual(pathlib.Path(os.environ["EVA_LOG_DIR"]), self.old / "logs")
                from utils.instance_lock import _held
                for lock in list(_held.values()):
                    lock.release()

    def test_it_runs_once_per_process(self):
        self.make_old()
        env = {"EVA_CONFIG_DIR": str(self.new), "EVA_LEGACY_DATA_DIR": str(self.old)}
        with patch.dict(os.environ, env):
            first = legacy_data.ensure_data_folder()
            self.assertEqual(first["state"], "copied")
            with patch.object(legacy_data, "migrate", side_effect=AssertionError("ran twice")):
                self.assertIs(legacy_data.ensure_data_folder(), first)

    def test_the_users_eva_env_is_copied_before_the_shipped_one_can_seed_the_new_folder(self):
        from config import env_file
        self.make_old()
        shipped = self.tmp / "program" / "eva.env"
        shipped.parent.mkdir()
        shipped.write_text("OLLAMA_HOST=http://shipped\n", encoding="utf-8")
        env = {"EVA_CONFIG_DIR": str(self.new), "EVA_LEGACY_DATA_DIR": str(self.old)}
        with patch.dict(os.environ, env), patch.object(env_file, "_SHIPPED", shipped):
            path = env_file.eva_env_path()
        self.assertEqual(path, self.new / "eva.env")
        self.assertEqual(path.read_text(encoding="utf-8"), "OLLAMA_HOST=http://127.0.0.1:11500\n")

    def test_without_an_old_folder_the_shipped_eva_env_still_seeds_as_before(self):
        from config import env_file
        shipped = self.tmp / "program" / "eva.env"
        shipped.parent.mkdir()
        shipped.write_text("A=1\n", encoding="utf-8")
        with patch.dict(os.environ, {"EVA_CONFIG_DIR": str(self.new)}), patch.object(env_file, "_SHIPPED", shipped):
            os.environ.pop("EVA_LEGACY_DATA_DIR", None)
            self.assertEqual(env_file.eva_env_path().read_text(encoding="utf-8"), "A=1\n")


class TestWiring(unittest.TestCase):
    def test_the_packaged_entry_point_copies_after_the_lock_and_before_the_application_loads(self):
        src = (BACKEND / "entrypoint.py").read_text(encoding="utf-8")
        lock, copy, load = src.index("acquire_or_exit()"), src.index("ensure_data_folder()"), src.index("from main import app")
        self.assertLess(lock, copy)
        self.assertLess(copy, load)
        self.assertIn("EXIT_ALREADY_RUNNING", src[copy:load])

    def test_eva_env_resolution_copies_first(self):
        src = (BACKEND / "config" / "env_file.py").read_text(encoding="utf-8")
        self.assertLess(src.index("ensure_data_folder()"), src.index("shutil.copy2(_SHIPPED, target)"))

    def test_the_result_is_logged_once_logging_is_ready(self):
        self.assertIn("_legacy_data.LAST_RESULT", (BACKEND / "main.py").read_text(encoding="utf-8"))

    def test_the_module_needs_no_settings(self):
        import ast
        tree = ast.parse((BACKEND / "config" / "legacy_data.py").read_text(encoding="utf-8"))
        top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        mods = {(n.module if isinstance(n, ast.ImportFrom) else n.names[0].name) for n in top}
        self.assertFalse({m for m in mods if m and m.startswith(("config", "core", "api"))}, mods)


if __name__ == "__main__":
    unittest.main()
