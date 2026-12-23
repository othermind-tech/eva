"""
B-109 (2026-12-06): a script daemon finds an interpreter that actually runs.

Found live on the packaged build: `python3` on the PATH was the Windows Store shortcut (exists, exits 9009 "Python was not found"),
and a script daemon failed for good on a machine whose `python` worked. The packaged backend has no Python of its own, so it asks the
machine; it must check the answer. The fakes here are tiny batch files (Windows) or shell scripts (elsewhere) in temporary PATH folders.
"""
import os
import pathlib
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.daemons import script_runner as sr

WIN = os.name == "nt"


def fake(folder: pathlib.Path, name: str, behaviour: str) -> str:
    """An executable called ``name`` in ``folder``: 'stub' (exit 9009), 'py311', 'py37', 'bash', 'broken-bash', or 'forward' (runs this
    test's real Python with the same arguments)."""
    out = {"py311": "3.11", "py37": "3.7", "bash": "eva-ok", "broken-bash": "no distribution installed"}
    if WIN:
        path = folder / (name + ".bat")
        if behaviour == "stub":
            body = "@echo Python was not found; run without arguments to install from the Microsoft Store\r\n@exit /b 9009\r\n"
        elif behaviour == "broken-bash":
            body = f"@echo {out[behaviour]}\r\n@exit /b 1\r\n"
        elif behaviour == "forward":
            body = f'@"{sys.executable}" %*\r\n'
        elif behaviour == "py-exit1":
            body = "@echo 3.11\r\n@exit /b 1\r\n"
        elif behaviour == "odd-bash":
            body = "@echo hello\r\n"
        elif behaviour == "slow":
            body = '@"%SystemRoot%\\System32\\PING.EXE" -n 3 127.0.0.1 >nul\r\n@echo 3.11\r\n'    # absolute: the test's PATH has no system folder
        else:
            body = f"@echo {out[behaviour]}\r\n"
        path.write_text(body, encoding="utf-8")
    else:
        path = folder / name
        if behaviour == "stub":
            body = "#!/bin/sh\necho 'Python was not found' >&2\nexit 9009\n"
        elif behaviour == "broken-bash":
            body = f"#!/bin/sh\necho '{out[behaviour]}'\nexit 1\n"
        elif behaviour == "forward":
            body = f'#!/bin/sh\nexec "{sys.executable}" "$@"\n'
        elif behaviour == "py-exit1":
            body = "#!/bin/sh\nprintf '3.11'\nexit 1\n"
        elif behaviour == "odd-bash":
            body = "#!/bin/sh\necho hello\n"
        elif behaviour == "slow":
            body = "#!/bin/sh\n/bin/sleep 2\nprintf '3.11'\n"
        else:
            body = f"#!/bin/sh\nprintf '%s' '{out[behaviour]}'\n"
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


class Machine(unittest.TestCase):
    """A machine whose PATH is the folders the test makes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        sr._probed.clear()
        self.addCleanup(sr._probed.clear)
        self.dirs = []

    def same(self, got, want):
        """The same command, whatever the case of the file's extension (Windows gives .BAT from PATHEXT)."""
        norm = lambda c: None if c is None else [os.path.normcase(c[0])] + list(c[1:])   # noqa: E731
        self.assertEqual(norm(got), norm(want))

    def folder(self, name="bin"):
        d = self.root / f"{len(self.dirs)}_{name}"
        d.mkdir()
        self.dirs.append(d)
        return d

    def path(self, **extra):
        env = {"PATH": os.pathsep.join(str(d) for d in self.dirs), **extra}
        if "EVA_SCRIPT_PYTHON" not in extra:
            env["EVA_SCRIPT_PYTHON"] = ""
        return patch.dict(os.environ, env)


class TestPython(Machine):

    def test_a_store_stub_in_front_of_a_working_python_is_skipped(self):
        stub = fake(self.folder("WindowsApps"), "python3", "stub")
        good = fake(self.folder(), "python", "py311")
        with self.path():
            self.same(sr.find_python(), [good])
            self.assertNotEqual(os.path.normcase(sr.find_python()[0]), os.path.normcase(stub))

    def test_the_first_that_works_wins_not_the_first_name(self):
        fake(self.folder(), "python3", "stub")
        second = fake(self.folder(), "python3", "py311")
        fake(self.folder(), "python", "py311")
        with self.path():
            self.same(sr.find_python(), [second])                    # a second `python3` further along the PATH

    def test_one_that_prints_a_version_but_exits_with_an_error_is_not_used(self):
        fake(self.folder(), "python3", "py-exit1")
        good = fake(self.folder(), "python", "py311")
        with self.path():
            self.same(sr.find_python(), [good])

    def test_the_store_hint_is_given_only_for_a_windowsapps_stub(self):
        fake(self.folder("bin"), "python3", "stub")                          # a stub, but not under WindowsApps
        with self.path():
            self.assertIsNone(sr.find_python())
            why = sr.why_no_interpreter(pathlib.Path("job.py"))
        self.assertIn("none of them runs", why)
        self.assertNotIn("Store", why)

    def test_a_python_that_is_too_old_is_skipped(self):
        fake(self.folder(), "python3", "py37")
        good = fake(self.folder(), "python", "py311")
        with self.path():
            self.same(sr.find_python(), [good])

    def test_the_py_launcher_is_the_last_resort(self):
        fake(self.folder(), "python3", "stub")
        launcher = fake(self.folder(), "py", "py311")
        with self.path():
            self.same(sr.find_python(), [launcher, "-3"])

    def test_nothing_that_works_says_why_and_what_to_do(self):
        fake(self.folder("WindowsApps"), "python3", "stub")
        fake(self.folder(), "python", "stub")
        with self.path():
            self.assertIsNone(sr.find_python())
            why = sr.why_no_interpreter(pathlib.Path("job.py"))
        self.assertIn("2 found on the PATH, none of them runs", why)
        self.assertIn("Store", why)                                         # a WindowsApps stub is named as such
        self.assertIn("Install Python", why)
        self.assertIn("EVA_SCRIPT_PYTHON", why)
        self.assertIn(".bat or .ps1", why)

    def test_no_python_at_all(self):
        self.folder()
        with self.path():
            self.assertIsNone(sr.find_python())
            self.assertIn("No python3, python or py was found on the PATH", sr._probed[("python", "", os.environ["PATH"])][1])

    def test_an_explicit_choice_is_used_even_when_the_path_has_none(self):
        self.folder()
        chosen = fake(self.folder("elsewhere"), "mypython", "py311")
        with self.path(EVA_SCRIPT_PYTHON=chosen):
            self.same(sr.find_python(), [chosen])

    def test_an_explicit_choice_that_does_not_run_is_refused_not_replaced(self):
        bad = fake(self.folder(), "mypython", "stub")
        fake(self.folder(), "python", "py311")                               # a good one on the PATH is NOT quietly used instead
        with self.path(EVA_SCRIPT_PYTHON=bad):
            self.assertIsNone(sr.find_python())
            why = sr.why_no_interpreter(pathlib.Path("job.py"))
        self.assertIn("EVA_SCRIPT_PYTHON is set to", why)
        self.assertIn(bad, why)

    def test_a_dev_run_uses_its_own_python_without_asking_the_machine(self):
        self.folder()
        with self.path(), patch.object(sr, "_runs", side_effect=AssertionError("must not probe")):
            cmd = sr.command_for(pathlib.Path("a.py"))
        self.assertEqual(cmd[0], sys.executable)

    def test_a_packaged_run_asks_the_machine(self):
        good = fake(self.folder(), "python", "py311")
        with self.path(), patch.object(sys, "frozen", True, create=True):
            cmd = sr.command_for(pathlib.Path("a.py"))
        self.same(cmd, [good, "-X", "utf8", "a.py"])


class TestTheCache(Machine):

    def counting(self):
        calls = []
        real = sr._runs

        def wrapper(prefix, args):
            calls.append(prefix)
            return real(prefix, args)
        return calls, patch.object(sr, "_runs", wrapper)

    def test_a_found_python_is_asked_once(self):
        fake(self.folder(), "python", "py311")
        calls, patcher = self.counting()
        with self.path(), patcher:
            sr.find_python()
            sr.find_python()
            sr.find_python()
        self.assertEqual(len(calls), 1)

    def test_a_changed_path_is_asked_again(self):
        first = self.folder()
        fake(first, "python", "py311")
        calls, patcher = self.counting()
        with self.path(), patcher:
            sr.find_python()
            fake(self.folder(), "python3", "py311")
            with self.path():                                                 # the PATH now has another folder
                self.assertEqual(sr.find_python()[0].lower(), str(self.dirs[1] / ("python3.bat" if WIN else "python3")).lower())
        self.assertGreaterEqual(len(calls), 2)

    def test_a_failure_is_remembered_for_a_minute_and_then_looked_at_again(self):
        fake(self.folder(), "python", "stub")
        calls, patcher = self.counting()
        with self.path(), patcher:
            self.assertIsNone(sr.find_python())
            self.assertIsNone(sr.find_python())
            self.assertEqual(len(calls), 1)                                   # not asked again at once
            with patch.object(sr, "_RECHECK_FAILED_SECONDS", 0):              # a minute later: asked again
                self.assertIsNone(sr.find_python())
            self.assertEqual(len(calls), 2)

    def test_installing_python_is_noticed_after_a_failure(self):
        self.folder()
        with self.path():
            self.assertIsNone(sr.find_python())
            good = fake(self.dirs[0], "python", "py311")
            with patch.object(sr, "_RECHECK_FAILED_SECONDS", 0):
                self.same(sr.find_python(), [good])


class TestBash(Machine):

    def test_a_bash_that_does_not_work_is_skipped(self):
        fake(self.folder(), "bash", "broken-bash")                            # the WSL launcher with no distribution
        good = fake(self.folder("git"), "bash", "bash")
        with self.path():
            self.same(sr.find_bash(), [good])

    def test_a_bash_that_exits_cleanly_without_running_the_command_is_skipped(self):
        fake(self.folder(), "bash", "odd-bash")
        good = fake(self.folder("git"), "bash", "bash")
        with self.path():
            self.same(sr.find_bash(), [good])

    def test_a_sh_script_is_run_with_the_one_that_works(self):
        fake(self.folder(), "bash", "broken-bash")
        good = fake(self.folder(), "sh", "bash")
        with self.path():
            self.same(sr.command_for(pathlib.Path("a.sh")), [good, "a.sh"])

    def test_no_bash_says_what_to_do(self):
        self.folder()
        with self.path():
            self.assertIsNone(sr.command_for(pathlib.Path("a.sh")))
            why = sr.why_no_interpreter(pathlib.Path("a.sh"))
        self.assertIn("No bash or sh was found on the PATH", why)
        if WIN:
            self.assertIn("Git for Windows", why)


class TestARun(Machine):
    """Through run_script, as a script daemon does."""

    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.work.mkdir()
        self.script = self.work / "hello.py"
        self.script.write_text("print('hello from the script')\n", encoding="utf-8")

    async def run_it(self):
        return await sr.run_script(self.script, cwd=str(self.work), payload={})


class TestARunAsync(unittest.IsolatedAsyncioTestCase, TestARun):

    async def test_a_stub_first_on_the_path_no_longer_fails_the_script(self):
        fake(self.folder("WindowsApps"), "python3", "stub")
        fake(self.folder(), "python", "forward")                               # a working Python (this test's own, behind a launcher)
        with self.path(), patch.object(sys, "frozen", True, create=True):
            r = await self.run_it()
        self.assertEqual((r.outcome, r.exit_code), ("exited", 0), r.stderr or r.error)
        self.assertEqual(r.stdout.strip(), "hello from the script")

    async def test_with_nothing_that_works_the_run_is_a_clear_permanent_failure(self):
        fake(self.folder("WindowsApps"), "python3", "stub")
        with self.path(), patch.object(sys, "frozen", True, create=True):
            r = await self.run_it()
        c = sr.classify(r)
        self.assertEqual((r.outcome, c.failure_class, c.error_type), ("not_started", "permanent", "ScriptNotStarted"))
        self.assertIn("No interpreter for 'hello.py'", c.message)
        self.assertIn("none of them runs", c.message)
        self.assertIn("Install Python", c.message)

    async def test_the_lookup_does_not_block_the_event_loop(self):
        import asyncio
        import time
        fake(self.folder(), "python3", "slow")                                 # the probe itself takes a second or two
        ticks = []

        async def ticker():
            for _ in range(5):
                ticks.append(time.monotonic())
                await asyncio.sleep(0.05)

        started = time.monotonic()
        with self.path(), patch.object(sys, "frozen", True, create=True):
            await asyncio.gather(self.run_it(), ticker())
        self.assertGreater(time.monotonic() - started, 0.8)                    # the probe really was slow
        self.assertLess(ticks[0] - started, 0.5)                               # and the loop kept going while it ran


if __name__ == "__main__":
    unittest.main()
