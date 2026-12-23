# tests/test_log_rotation_unit.py
"""
Q-12: log retention.

The standard library's TimedRotatingFileHandler only counts a rolled-over file when its WHOLE suffix is a
plain date. EVA's HybridRotatingFileHandler names a second rollover on the same day ``server.log.2026-11-12.2``
(and ``.3`` ...), so those files were never counted and never deleted, whatever backupCount said. In the dev
log folder that left 143 errors files against a cap of 90, 84 server files against 30, 90 observability files
against 60 -- and the configured caps added up to about 8.4 GB.

These tests cover: the cap is now enforced for sequenced files, files are removed oldest-first in true
date-then-sequence order (``.2`` is older than ``.10``), the age limit, a startup prune with a visible log
line, streams do not touch each other's files, and the default ceiling stays under 1 GB.

Run with:
    pytest tests/test_log_rotation_unit.py -v
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from config.logging import HybridRotatingFileHandler, configure_logging

DAY = 86400


def _touch(path: Path, age_days: float = 0.0, text: str = "x\n") -> None:
    path.write_text(text, encoding="utf-8")
    if age_days:
        t = time.time() - age_days * DAY
        os.utime(path, (t, t))


class TestRetention(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="eva_logrot_"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.handlers = []

    def tearDown(self):
        for h in self.handlers:
            h.close()

    def _handler(self, name="server.log", **kw):
        h = HybridRotatingFileHandler(str(self.dir / name), **kw)
        self.handlers.append(h)
        return h

    def _rolled(self, name="server.log"):
        return sorted(p.name for p in self.dir.iterdir() if p.name.startswith(name + "."))

    # ---- the original bug ------------------------------------------------

    def test_same_day_rollovers_never_exceed_the_cap(self):
        """12 rollovers on one day with backup_count=3 used to leave 12 files; now at most 3."""
        h = self._handler(backup_count=3)
        logger = logging.getLogger("q12.cap")
        logger.propagate = False
        logger.addHandler(h)
        self.addCleanup(logger.removeHandler, h)
        for i in range(12):
            logger.warning("line %d", i)
            h.doRollover()
        self.assertLessEqual(len(self._rolled()), 3, self._rolled())
        self.assertTrue((self.dir / "server.log").exists())

    def test_sequence_order_is_numeric_not_alphabetical(self):
        """.2 is older than .10: with a cap of 3, the two oldest of five files must go."""
        for name in ("server.log.2026-11-10", "server.log.2026-11-10.2", "server.log.2026-11-10.10", "server.log.2026-11-11"):
            _touch(self.dir / name)
        _touch(self.dir / "server.log.2026-11-11.3")
        h = self._handler(backup_count=3)
        self.assertEqual(h.prune(), 2)
        self.assertEqual(self._rolled(), ["server.log.2026-11-10.10", "server.log.2026-11-11", "server.log.2026-11-11.3"])

    def test_getFilesToDelete_lists_without_deleting(self):
        for i in range(1, 6):
            _touch(self.dir / f"server.log.2026-11-1{i}")
        h = self._handler(backup_count=2)
        doomed = h.getFilesToDelete()
        self.assertEqual(len(doomed), 3)
        self.assertEqual(len(self._rolled()), 5)

    # ---- age limit --------------------------------------------------------

    def test_age_limit_removes_old_files_even_under_the_count_cap(self):
        _touch(self.dir / "server.log.2026-09-01", age_days=60)
        _touch(self.dir / "server.log.2026-09-02.2", age_days=45)
        _touch(self.dir / "server.log.2026-11-10", age_days=2)
        h = self._handler(backup_count=50, max_age_days=30)
        self.assertEqual(h.prune(), 2)
        self.assertEqual(self._rolled(), ["server.log.2026-11-10"])

    def test_age_limit_zero_means_no_age_limit(self):
        _touch(self.dir / "server.log.2026-01-01", age_days=300)
        h = self._handler(backup_count=50, max_age_days=0)
        self.assertEqual(h.prune(), 0)
        self.assertEqual(len(self._rolled()), 1)

    # ---- what must not be touched ----------------------------------------

    def test_other_streams_and_unrelated_files_are_left_alone(self):
        for i in range(1, 6):
            _touch(self.dir / f"server.log.2026-11-1{i}")
            _touch(self.dir / f"errors.log.2026-11-1{i}")
        for name in ("server.log.bak", "server.log.2026-11-1x", "server.log.old.2", "notes.txt"):
            _touch(self.dir / name)
        h = self._handler(backup_count=2)
        self.assertEqual(h.prune(), 3)
        self.assertEqual(len(self._rolled("errors.log")), 5)
        for name in ("server.log.bak", "server.log.2026-11-1x", "server.log.old.2", "notes.txt"):
            self.assertTrue((self.dir / name).exists(), name)

    def test_the_current_file_is_never_pruned(self):
        _touch(self.dir / "server.log", age_days=400)
        h = self._handler(backup_count=1, max_age_days=1)
        h.prune()
        self.assertTrue((self.dir / "server.log").exists())

    def test_a_rollover_counts_the_files_it_removes(self):
        h = self._handler(backup_count=2)
        for i in range(2, 7):
            _touch(self.dir / f"server.log.2026-10-0{i}")
        _touch(self.dir / "server.log", text="live\n")
        self.assertEqual(h.removed_count, 0)
        h.doRollover()                       # 5 old + the new one = 6, cap 2: four are removed by the rollover itself
        self.assertEqual(h.removed_count, 4)
        self.assertEqual(len(self._rolled()), 2)
        self.assertEqual(h.prune(), 0)       # nothing left for prune(); the total must not change
        self.assertEqual(h.removed_count, 4)

    def test_prune_on_an_empty_folder_is_a_no_op(self):
        self.assertEqual(self._handler(backup_count=5, max_age_days=30).prune(), 0)


class TestStartupPruneAndSettings(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="eva_logrot_cfg_"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        root = logging.getLogger()
        obs = logging.getLogger("eva.observability")
        self._before = (list(root.handlers), list(obs.handlers), root.level, obs.propagate)

    def tearDown(self):
        root = logging.getLogger()
        obs = logging.getLogger("eva.observability")
        for logger, original in ((root, self._before[0]), (obs, self._before[1])):
            for h in list(logger.handlers):
                if h not in original:
                    logger.removeHandler(h)
                    h.close()
        root.setLevel(self._before[2])
        obs.propagate = self._before[3]

    def test_configure_logging_prunes_old_files_and_says_so(self):
        for i in range(1, 8):
            _touch(self.dir / f"errors.log.2026-10-0{i}")
            _touch(self.dir / f"errors.log.2026-10-0{i}.2")
        with patch("config.settings.LOG_ERROR_BACKUP_COUNT", 4), patch("config.settings.LOG_MAX_AGE_DAYS", 0):
            with self.assertLogs("config.logging", level="INFO") as captured:
                configure_logging(log_dir=str(self.dir))
        left = [p for p in self.dir.iterdir() if p.name.startswith("errors.log.")]
        self.assertLessEqual(len(left), 4 + 1, sorted(p.name for p in left))   # +1: the rotate-on-start file, if any
        line = "\n".join(captured.output)
        self.assertIn("Log retention applied", line)
        self.assertRegex(line, r"removed \d+ old log file")

    def test_configure_logging_applies_the_age_limit_at_startup(self):
        """The age limit through the real startup path (the test above switches it off): rolled-over files older
        than the limit go, in every stream and whatever their count; recent files, the live files and anything
        that is not a rollover file stay; the log line counts exactly what was removed."""
        _touch(self.dir / "server.log.2026-08-15", age_days=80)
        _touch(self.dir / "server.log.2026-08-15.2", age_days=80)
        _touch(self.dir / "server.log.2026-11-12", age_days=1)
        for i in range(2, 5):
            _touch(self.dir / f"errors.log.2026-10-01.{i}", age_days=40)
        _touch(self.dir / "errors.log.2026-11-12", age_days=2)
        _touch(self.dir / "server.log.bak", age_days=80)
        _touch(self.dir / "notes.txt", age_days=80)
        with patch("config.settings.LOG_MAX_AGE_DAYS", 30):
            with self.assertLogs("config.logging", level="INFO") as captured:
                configure_logging(log_dir=str(self.dir))
        names = {p.name for p in self.dir.iterdir()}
        for gone in ("server.log.2026-08-15", "server.log.2026-08-15.2",
                     "errors.log.2026-10-01.2", "errors.log.2026-10-01.3", "errors.log.2026-10-01.4"):
            self.assertNotIn(gone, names)
        for kept in ("server.log.2026-11-12", "errors.log.2026-11-12", "server.log.bak", "notes.txt"):
            self.assertIn(kept, names)
        self.assertRegex("\n".join(captured.output), r"removed 5 old log file\(s\) across 3 stream\(s\)")

    def test_the_startup_line_counts_every_file_removed_including_those_removed_by_the_startup_rollover(self):
        """A normal restart has non-empty live files, so the startup rollover itself deletes files (the stdlib's
        doRollover applies the cap and the age limit). The line must count those too: on the live folder it
        reported 11 while 14 were deleted, and on a plain restart it said 0 while files were being removed."""
        _touch(self.dir / "server.log.2026-08-15", age_days=80)
        _touch(self.dir / "server.log.2026-08-15.2", age_days=80)
        _touch(self.dir / "server.log.2026-11-12", age_days=1)
        for i in range(2, 52):
            _touch(self.dir / f"errors.log.2026-10-01.{i}", age_days=1)
        _touch(self.dir / "errors.log.2026-11-13")
        _touch(self.dir / "server.log", text="previous run\n")      # non-empty live files: the rollover path
        _touch(self.dir / "errors.log", text="previous warning\n")
        rollover = lambda: {p.name for p in self.dir.iterdir() if re.search(r"\.log\.\d{4}-\d{2}-\d{2}", p.name)}
        before = rollover()
        with patch("config.settings.LOG_MAX_AGE_DAYS", 30), patch("config.settings.LOG_ERROR_BACKUP_COUNT", 40):
            with self.assertLogs("config.logging", level="INFO") as captured:
                configure_logging(log_dir=str(self.dir))
        deleted = before - rollover()
        self.assertGreaterEqual(len(deleted), 12, sorted(deleted))      # the scenario really deletes files
        said = [int(m) for m in re.findall(r"removed (\d+) old log file", "\n".join(captured.output))]
        self.assertEqual(said, [len(deleted)], f"line said {said}, files really deleted: {len(deleted)}")

    def _wipe_handlers(self, *, include_observability=False):
        """What Alembic's fileConfig() did to the root logger before the lifespan guard in main.py (and, when asked,
        a whole process restart): drop and close the file handlers this test's configure_logging calls created."""
        loggers = [(logging.getLogger(), self._before[0])]
        if include_observability:
            loggers.append((logging.getLogger("eva.observability"), self._before[1]))
        for logger, original in loggers:
            for h in list(logger.handlers):
                if h not in original and isinstance(h, logging.FileHandler):
                    logger.removeHandler(h)
                    h.close()

    def _rolled_by_stream(self):
        rolled = [p.name for p in self.dir.iterdir() if re.search(r"\.log\.\d{4}-\d{2}-\d{2}", p.name)]
        return {stream: sorted(n for n in rolled if n.startswith(stream + "."))
                for stream in ("server.log", "errors.log", "observability.log")}

    def test_one_start_rotates_each_stream_once_even_though_logging_is_configured_twice(self):
        """main.py configures logging at import and again in the lifespan, after Alembic's fileConfig() may have
        dropped the handlers. The previous run's logs must be rolled over once per start: the second call must not
        roll the few seconds the new run has written into another file (it did: a ``.3`` / ``.2`` file per stream
        per start, using up the retention cap)."""
        import config.logging as cl
        for name in ("server.log", "errors.log", "observability.log"):
            _touch(self.dir / name, text="previous run\n")
        with patch.object(cl, "_rotated_on_start", set(), create=True), patch("config.settings.LOG_MAX_AGE_DAYS", 30):
            configure_logging(log_dir=str(self.dir))                       # main.py, at import
            first = self._rolled_by_stream()
            self.assertEqual({k: len(v) for k, v in first.items()}, {"server.log": 1, "errors.log": 1, "observability.log": 1}, first)

            self._wipe_handlers()                                          # Alembic's fileConfig()
            for name in ("server.log", "errors.log"):
                with open(self.dir / name, "a", encoding="utf-8") as f:    # what the new run wrote in its first seconds
                    f.write("new run line\n")
            configure_logging(log_dir=str(self.dir))                       # the lifespan guard
            self.assertEqual(self._rolled_by_stream(), first, "the second call rolled the live files over again")
            for name in ("server.log", "errors.log"):
                self.assertIn("new run line", (self.dir / name).read_text(encoding="utf-8"))

            # A genuine restart is a new process: the memory is gone, the previous run's logs are rolled again.
            self._wipe_handlers(include_observability=True)
            cl._rotated_on_start.clear()
            for name in ("server.log", "errors.log", "observability.log"):
                with open(self.dir / name, "a", encoding="utf-8") as f:
                    f.write("end of run\n")
            configure_logging(log_dir=str(self.dir))
            after_restart = self._rolled_by_stream()
            self.assertEqual({k: len(v) for k, v in after_restart.items()}, {"server.log": 2, "errors.log": 2, "observability.log": 2}, after_restart)

    def test_default_ceiling_is_under_one_gigabyte(self):
        if any(k.startswith("EVA_LOG_") for k in os.environ):
            self.skipTest("an EVA_LOG_* environment override is set")
        import config.settings as s
        worst = (s.LOG_SERVER_MAX_BYTES * (s.LOG_SERVER_BACKUP_COUNT + 1)
                 + s.LOG_OBS_MAX_BYTES * (s.LOG_OBS_BACKUP_COUNT + 1)
                 + s.LOG_ERROR_MAX_BYTES * (s.LOG_ERROR_BACKUP_COUNT + 1))
        self.assertLess(worst, 1024 ** 3, f"worst case {worst / 1e6:.0f} MB")
        self.assertGreater(worst, 700 * 1024 ** 2, "ceiling lowered more than intended")
        self.assertEqual(s.LOG_MAX_AGE_DAYS, 30)


if __name__ == "__main__":
    unittest.main()
