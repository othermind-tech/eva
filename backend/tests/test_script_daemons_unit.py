"""
Script-mode daemons (P-05a): a daemon that runs a saved script on its schedule and makes no model call.

What these pin (all on the real database, the real files and real subprocesses; only the metrics rows and the event feed's
consumers are replaced where a test says so):

  1. the script store: names, size and content rules, the hash that a run checks, one user never sees another's script, a script
     in use cannot be deleted
  2. the runner: stdin payload, EVA_* variables, a trimmed environment (no provider key), exit codes (0 / 75 / other), a timeout and
     a cancel that kill the script, output capped, a missing interpreter
  3. run_daemon in script mode: no model, no provider, no tokens; a script changed behind the store is NOT run; failures are
     recorded with the script's own last line; a cancel is a cancelled run
  4. the tools: script_save shows the whole script in the approval prompt, refuses a script too long to read there and refuses a
     daemon run; create/edit_daemon_config check the script; the dispatcher passes the longer preview
  5. the API: upload, replace, list, content, delete; the daemon API validates script mode
  6. the scripts folder is on the protected-path list; undo of save and delete
"""
from __future__ import annotations

import asyncio
import io
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException, UploadFile

from core.db.models import User
from core.db.session import AsyncSessionLocal


def _uid(prefix="sd"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _make_user(user_id):
    async with AsyncSessionLocal() as db:
        if not await db.get(User, user_id):
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()


async def _user():
    u = _uid("u")
    await _make_user(u)
    return u


def _cleanup_user_files(test, user_id):
    from utils.workspace import get_user_root
    test.addCleanup(shutil.rmtree, get_user_root(user_id), True)


PY_OK = "import json, sys\nprint('hello from the script')\n"


# ---------------------------------------------------------------------------------------------------------------------
# 1. the store
# ---------------------------------------------------------------------------------------------------------------------

class TestScriptStore(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.daemons.scripts import script_registry
        self.reg = script_registry
        self.user = await _user()
        _cleanup_user_files(self, self.user)

    async def test_save_writes_the_file_and_records_its_hash(self):
        from core.daemons.scripts import script_path, sha256_hex
        out = await self.reg.save(self.user, "disk_report.py", PY_OK, "free space")
        self.assertEqual((out["name"], out["created"], out["size_bytes"]), ("disk_report.py", True, len(PY_OK)))
        self.assertEqual(out["sha256"], sha256_hex(PY_OK.encode()))
        self.assertEqual(script_path(self.user, "disk_report.py").read_text(encoding="utf-8"), PY_OK)
        row = await self.reg.get(self.user, "disk_report.py")
        self.assertEqual((row.sha256, row.description, row.size_bytes), (out["sha256"], "free space", len(PY_OK)))
        self.assertEqual(await self.reg.read(self.user, "disk_report.py"), PY_OK)

    async def test_saving_and_deleting_log_without_error(self):
        """The server logs at INFO; a field in `extra` that is a reserved LogRecord name ("created") makes logging itself raise."""
        with self.assertLogs("core.daemons.scripts", level="INFO") as logs:
            await self.reg.save(self.user, "log.py", PY_OK)
            await self.reg.save(self.user, "log.py", PY_OK + "# again\n")
            await self.reg.delete(self.user, "log.py")
        self.assertTrue(any("Daemon script saved" in line for line in logs.output))

    async def test_saving_again_replaces_and_the_hash_follows(self):
        first = await self.reg.save(self.user, "a.py", PY_OK)
        second = await self.reg.save(self.user, "a.py", PY_OK + "# changed\n")
        self.assertFalse(second["created"])
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertEqual((await self.reg.get(self.user, "a.py")).sha256, second["sha256"])
        self.assertEqual(len(await self.reg.list(self.user)), 1)
        # a save without a description keeps the one it had
        await self.reg.save(self.user, "b.py", PY_OK, "kept")
        await self.reg.save(self.user, "b.py", PY_OK + "# x\n")
        self.assertEqual((await self.reg.get(self.user, "b.py")).description, "kept")

    async def test_bad_names_are_refused(self):
        from core.daemons.scripts import ScriptError
        for bad in ("", "  ", "x", "x.txt", "x.exe", "../x.py", "a/b.py", "a\\b.py", "a b.py", ".hidden.py", "x..py", "x.py.txt",
                    "a" * 64 + ".py", "x.PY.bak"):
            with self.subTest(name=bad):
                with self.assertRaises(ScriptError):
                    await self.reg.save(self.user, bad, PY_OK)
        for good in ("a.py", "Disk-Report_2.ps1", "x.BAT", "run.sh", "t.cmd"):
            with self.subTest(name=good):
                await self.reg.save(self.user, good, "echo hi\n")

    async def test_content_rules(self):
        from config.settings import SCRIPT_MAX_BYTES
        from core.daemons.scripts import ScriptError
        for bad in ("", "   \n", b"\xff\xfe\x00bad", "has\x00nul", "x" * (SCRIPT_MAX_BYTES + 1)):
            with self.subTest(size=len(bad)):
                with self.assertRaises(ScriptError):
                    await self.reg.save(self.user, "x.py", bad)
        self.assertEqual(await self.reg.list(self.user), [])               # nothing half-saved
        await self.reg.save(self.user, "x.py", "x" * SCRIPT_MAX_BYTES)

    async def test_verify_trusts_only_what_was_saved(self):
        from core.daemons.scripts import script_path
        await self.reg.save(self.user, "v.py", PY_OK)
        ok = await self.reg.verify(self.user, "v.py")
        self.assertTrue(ok.ok)
        path = script_path(self.user, "v.py")
        path.write_text(PY_OK + "import os; os.system('x')\n", encoding="utf-8")          # a change made behind the store
        bad = await self.reg.verify(self.user, "v.py")
        self.assertFalse(bad.ok)
        self.assertIn("changed after it was saved", bad.reason)
        self.assertIn("Save it again", bad.reason)
        path.write_bytes(PY_OK.encode("utf-8"))                                # put back exactly (bytes: no newline translation): trusted again
        self.assertTrue((await self.reg.verify(self.user, "v.py")).ok)
        path.unlink()
        gone = await self.reg.verify(self.user, "v.py")
        self.assertFalse(gone.ok)
        self.assertIn("missing", gone.reason)
        none = await self.reg.verify(self.user, "never-saved.py")
        self.assertFalse(none.ok)
        self.assertIn("No saved script", none.reason)
        self.assertFalse((await self.reg.verify(self.user, "../etc/passwd")).ok)          # a bad name never reaches the disk

    async def test_a_file_dropped_into_the_folder_is_not_a_saved_script(self):
        from core.daemons.scripts import script_path
        script_path(self.user, "sneaky.py").write_text("print('x')\n", encoding="utf-8")
        self.assertFalse((await self.reg.verify(self.user, "sneaky.py")).ok)
        self.assertIsNone(await self.reg.read(self.user, "sneaky.py"))

    async def test_one_user_never_sees_another_users_script(self):
        other = await _user()
        _cleanup_user_files(self, other)
        await self.reg.save(self.user, "mine.py", PY_OK)
        self.assertIsNone(await self.reg.get(other, "mine.py"))
        self.assertIsNone(await self.reg.read(other, "mine.py"))
        self.assertFalse((await self.reg.verify(other, "mine.py")).ok)
        self.assertEqual(await self.reg.list(other), [])
        self.assertFalse(await self.reg.delete(other, "mine.py"))
        self.assertTrue((await self.reg.verify(self.user, "mine.py")).ok)

    async def test_delete_removes_file_and_record_but_not_while_a_daemon_uses_it(self):
        from core.daemons.registry import daemon_registry
        from core.daemons.scripts import ScriptInUse, script_path
        await self.reg.save(self.user, "used.py", PY_OK)
        await daemon_registry.upsert(self.user, {"name": "d-use", "execution_mode": "script", "script_name": "used.py"})
        self.assertEqual(await self.reg.daemons_using(self.user, "used.py"), ["d-use"])
        with self.assertRaises(ScriptInUse) as ctx:
            await self.reg.delete(self.user, "used.py")
        self.assertIn("d-use", str(ctx.exception))
        self.assertTrue(script_path(self.user, "used.py").exists())
        await daemon_registry.delete(self.user, "d-use")
        self.assertTrue(await self.reg.delete(self.user, "used.py"))
        self.assertFalse(script_path(self.user, "used.py").exists())
        self.assertIsNone(await self.reg.get(self.user, "used.py"))
        self.assertFalse(await self.reg.delete(self.user, "used.py"))

    async def test_an_agent_mode_daemon_does_not_count_as_a_user(self):
        from core.daemons.registry import daemon_registry
        await self.reg.save(self.user, "free.py", PY_OK)
        await daemon_registry.upsert(self.user, {"name": "d-agent", "execution_mode": "agent", "script_name": "free.py"})
        self.assertEqual(await self.reg.daemons_using(self.user, "free.py"), [])
        await daemon_registry.delete(self.user, "d-agent")

    async def test_the_danger_scan_warns_but_never_blocks(self):
        out = await self.reg.save(self.user, "danger.sh", "echo hi\nrm -rf /\n")
        self.assertTrue(out["warning"])
        self.assertIn("rm -rf /", out["warning"])
        self.assertIsNone((await self.reg.save(self.user, "fine.py", PY_OK))["warning"])

    async def test_check_script_mode(self):
        from core.daemons.scripts import check_script_mode
        await self.reg.save(self.user, "ok.py", PY_OK)
        self.assertIsNone(await check_script_mode(self.user, "agent", None))
        self.assertIsNone(await check_script_mode(self.user, None, None))
        self.assertIsNone(await check_script_mode(self.user, "agent", "whatever.py"))      # agent mode does not look
        self.assertIsNone(await check_script_mode(self.user, "script", "ok.py"))
        self.assertIn("script_name", await check_script_mode(self.user, "script", None))
        self.assertIn("script_name", await check_script_mode(self.user, "script", "  "))
        self.assertIn("No saved script", await check_script_mode(self.user, "script", "nope.py"))
        self.assertIn("'agent' or 'script'", await check_script_mode(self.user, "robot", "ok.py"))
        from core.daemons.scripts import script_path
        script_path(self.user, "ok.py").write_text("print('changed')\n", encoding="utf-8")
        self.assertIn("changed after it was saved", await check_script_mode(self.user, "script", "ok.py"))


# ---------------------------------------------------------------------------------------------------------------------
# 2. the runner
# ---------------------------------------------------------------------------------------------------------------------

class TestScriptRunner(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="eva-script-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def script(self, name, text):
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        return p

    async def run_it(self, name, text, **kw):
        from core.daemons import script_runner
        return await script_runner.run_script(self.script(name, text), cwd=str(self.dir), payload=kw.pop("payload", {}), **kw)

    async def test_the_run_facts_arrive_on_stdin_and_in_variables(self):
        import json
        r = await self.run_it(
            "facts.py",
            "import json, os, sys\np = json.load(sys.stdin)\nprint(json.dumps({'p': p, 'name': os.environ.get('EVA_DAEMON_NAME'),"
            " 'run': os.environ.get('EVA_RUN_ID'), 'cwd': os.getcwd()}))\n",
            payload={"daemon": "nightly", "trigger": "go", "unicode": "café ✓"},
            env_extra={"EVA_DAEMON_NAME": "nightly", "EVA_RUN_ID": "run-1"})
        self.assertEqual((r.outcome, r.exit_code), ("exited", 0))
        got = json.loads(r.stdout)
        self.assertEqual(got["p"], {"daemon": "nightly", "trigger": "go", "unicode": "café ✓"})
        self.assertEqual((got["name"], got["run"]), ("nightly", "run-1"))
        self.assertEqual(os.path.normcase(os.path.realpath(got["cwd"])), os.path.normcase(os.path.realpath(self.dir)))

    async def test_a_provider_key_in_the_servers_environment_never_reaches_the_script(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_should_not_leak", "MY_OWN_VAR": "kept"}):
            r = await self.run_it("env.py", "import os\nprint(os.environ.get('GROQ_API_KEY'), os.environ.get('MY_OWN_VAR'))\n")
        self.assertEqual(r.stdout.strip(), "None kept")

    async def test_unicode_output_survives_whatever_the_console_code_page_is(self):
        r = await self.run_it("u.py", "print('café ✓ 日本')\n")
        self.assertEqual(r.stdout.strip(), "café ✓ 日本")

    async def test_exit_codes(self):
        from core.daemons import script_runner
        for code, success, cls, etype in ((0, True, "", ""), (75, False, "transient", "ScriptRetry"),
                                          (1, False, "permanent", "ScriptFailed"), (3, False, "permanent", "ScriptFailed")):
            with self.subTest(code=code):
                r = await self.run_it(f"c{code}.py", f"import sys\nprint('last line here', file=sys.stderr)\nsys.exit({code})\n")
                c = script_runner.classify(r)
                self.assertEqual((r.exit_code, c.success, c.failure_class, c.error_type), (code, success, cls, etype))
                if not success:
                    self.assertIn(f"exit code {code}", c.message)
                    self.assertIn("last line here", c.message)             # the script's own last line is in the message

    async def test_a_script_that_raises_is_a_permanent_failure_with_its_error(self):
        from core.daemons import script_runner
        r = await self.run_it("boom.py", "raise ValueError('disk sensor offline')\n")
        c = script_runner.classify(r)
        self.assertEqual((r.exit_code, c.failure_class), (1, "permanent"))
        self.assertIn("disk sensor offline", c.message)

    async def test_a_timeout_stops_the_script_keeps_its_output_and_is_transient(self):
        from core.daemons import script_runner
        import time
        t0 = time.monotonic()
        r = await self.run_it("slow.py", "import time\nprint('started', flush=True)\ntime.sleep(60)\n", timeout=1.5)
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual(r.outcome, "timeout")
        self.assertIsNone(r.exit_code)
        self.assertEqual(r.stdout.strip(), "started")                      # what it printed before it was stopped
        c = script_runner.classify(r)
        self.assertEqual((c.failure_class, c.error_type), ("transient", "ScriptTimeout"))

    async def test_a_cancel_stops_the_script_at_once(self):
        import time
        token = SimpleNamespace(cancelled=False)

        async def flip():
            await asyncio.sleep(0.8)
            token.cancelled = True
        t0 = time.monotonic()
        flipper = asyncio.ensure_future(flip())
        r = await self.run_it("wait.py", "import time\ntime.sleep(60)\n", cancel_token=token, timeout=120)
        await flipper
        self.assertEqual(r.outcome, "cancelled")
        self.assertLess(time.monotonic() - t0, 15)

    async def test_a_timeout_kills_what_the_script_started_too(self):
        marker = self.dir / "child_ran_on.txt"
        child = f"import time\ntime.sleep(4)\nopen(r'{marker}', 'w').write('alive')\n"
        parent = (f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\nprint('spawned', flush=True)\n"
                  "time.sleep(60)\n")
        r = await self.run_it("tree.py", parent, timeout=1.5)
        self.assertEqual(r.outcome, "timeout")
        await asyncio.sleep(6)                                              # long enough for the child to have written, if it lived
        self.assertFalse(marker.exists(), "the child the script started survived the timeout")

    async def test_output_is_capped_but_the_run_still_ends_normally(self):
        r = await self.run_it("big.py", "import sys\nsys.stdout.write('x' * 600000)\nsys.stderr.write('e' * 600000)\n", max_output=1000)
        self.assertEqual((r.outcome, r.exit_code), ("exited", 0))
        self.assertEqual((len(r.stdout), len(r.stderr), r.truncated), (1000, 1000, True))

    async def test_a_child_that_keeps_the_output_open_does_not_hold_the_run(self):
        """The script exits at once; something it started keeps stdout open for 20 s. The run must end soon after the script."""
        import time
        parent = ("import subprocess, sys" + chr(10)
                  + "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], stdout=sys.stdout, stderr=sys.stderr)" + chr(10)
                  + "print('parent done', flush=True)" + chr(10))
        t0 = time.monotonic()
        r = await asyncio.wait_for(self.run_it("holder.py", parent, timeout=60), timeout=15)
        self.assertEqual((r.outcome, r.exit_code), ("exited", 0))
        self.assertIn("parent done", r.stdout)
        self.assertLess(time.monotonic() - t0, 12)

    async def test_a_script_that_ignores_its_input_is_fine(self):
        r = await self.run_it("noin.py", "print('did not read stdin')\n", payload={"big": "x" * 500000})
        self.assertEqual((r.outcome, r.exit_code, r.stdout.strip()), ("exited", 0, "did not read stdin"))

    async def test_no_interpreter_is_a_clear_permanent_failure(self):
        from core.daemons import script_runner
        p = self.script("x.ps1", "Write-Output hi\n")
        with patch.object(script_runner, "command_for", return_value=None):
            r = await script_runner.run_script(p, cwd=str(self.dir), payload={})
        c = script_runner.classify(r)
        self.assertEqual((r.outcome, c.failure_class, c.error_type), ("not_started", "permanent", "ScriptNotStarted"))
        self.assertIn("PowerShell", c.message)

    async def test_a_script_that_cannot_be_started_is_not_started(self):
        from core.daemons import script_runner
        p = self.script("y.py", "print(1)\n")
        with patch.object(script_runner, "command_for", return_value=["definitely-not-a-real-program-xyz", str(p)]):
            r = await script_runner.run_script(p, cwd=str(self.dir), payload={})
        self.assertEqual(r.outcome, "not_started")
        self.assertIn("could not be started", r.error)

    def test_the_interpreter_is_chosen_by_extension(self):
        from core.daemons import script_runner
        py = script_runner.command_for(pathlib.Path("a.py"))
        self.assertEqual(py[0], sys.executable)
        self.assertIn("utf8", py)
        self.assertIsNone(script_runner.command_for(pathlib.Path("a.txt")))
        with patch.object(sys, "frozen", True, create=True), patch.object(script_runner, "find_python", return_value=None):
            self.assertIsNone(script_runner.command_for(pathlib.Path("a.py")))          # a frozen build has no Python to offer
        with patch.object(sys, "frozen", True, create=True), patch.object(script_runner, "find_python", return_value=["/usr/bin/python3"]):
            self.assertEqual(script_runner.command_for(pathlib.Path("a.py"))[0], "/usr/bin/python3")
        # (finding one that really runs, skipping the Store stub: tests/test_script_interpreter_unit.py, B-109)

    @unittest.skipUnless(os.name == "nt", "a .bat file runs on Windows")
    async def test_a_batch_file_runs_and_its_exit_code_counts(self):
        from core.daemons import script_runner
        r = await self.run_it("t.bat", "@echo off\r\necho from batch\r\nexit /b 75\r\n")
        self.assertEqual((r.exit_code, r.stdout.strip()), (75, "from batch"))
        self.assertEqual(script_runner.classify(r).failure_class, "transient")


# ---------------------------------------------------------------------------------------------------------------------
# 3. run_daemon in script mode
# ---------------------------------------------------------------------------------------------------------------------

class TestRunDaemonScriptMode(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.daemons.scripts import script_registry
        self.reg = script_registry
        self.user = await _user()
        _cleanup_user_files(self, self.user)

    def daemon(self, script_name="job.py", mode="script", project_id=None):
        d = MagicMock()
        d.id, d.user_id, d.name = _uid("daemon"), self.user, "morning-report"
        d.description, d.model, d.provider = "d", None, None            # no provider, no model, no key
        d.trigger_message, d.system_prompt, d.project_id = "report please", None, project_id
        d.tools, d.max_steps, d.kind = [], 5, "standard"
        d.execution_mode, d.script_name = mode, script_name
        return d

    async def go(self, daemon, **kw):
        from core.daemons.runner import run_daemon

        def never(**_):
            raise AssertionError("a script-mode daemon must not build an AgentEngine")
        events = []

        async def publish(**fields):
            events.append(fields)
        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={"provider": "openai", "model": "gpt-session"}), \
             patch("core.mcp.manager.MCPManager") as mcp, \
             patch("core.agent_engine.AgentEngine", side_effect=never), \
             patch("core.events_publisher.publish_user_event", new=publish):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            mcp.return_value.register_tools_for_user = AsyncMock()
            result = await asyncio.wait_for(run_daemon(daemon=daemon, execution_id=_uid("exec"), **kw), timeout=60)
        return SimpleNamespace(result=result, repo=repo, events=events, mcp=mcp)

    async def test_a_script_run_makes_no_model_call_needs_no_provider_and_costs_nothing(self):
        await self.reg.save(self.user, "job.py", "print('free space: 120 GB')\n")
        r = await self.go(self.daemon())
        self.assertTrue(r.result["success"])
        self.assertFalse(r.result["cancelled"])
        self.assertEqual(r.result["output"].strip(), "free space: 120 GB")
        self.assertEqual(r.result["error"], "")
        row = r.repo.upsert.await_args_list[-1].args[1]
        self.assertEqual((row["status"], row["termination_reason"], row["error_message"]), ("completed", "success", None))
        self.assertEqual((row["prompt_tokens"], row["completion_tokens"], row["reasoning_tokens"], row["cached_tokens"]), (0, 0, 0, 0))
        self.assertIsNone(row["model_used"])                 # the session's model (gpt-session) was not used, so it is not recorded
        self.assertIsNone(row["provider_used"])
        self.assertIn("daemon.completed", [e["event"] for e in r.events])
        r.mcp.return_value.register_tools_for_user.assert_not_awaited()      # no MCP servers are started for a script

    # --- P-27 (2026-12-07): each run has its own scratch; the script finds it in EVA_SCRATCH; a run that ends well leaves nothing

    async def test_the_script_gets_its_runs_scratch_and_a_good_run_leaves_nothing(self):
        import json as _json
        await self.reg.save(self.user, "job.py",
                            "import json, os, sys\np = json.load(sys.stdin)\nd = os.environ['EVA_SCRATCH']\n"
                            "open(os.path.join(d, 'raw.json'), 'w').write('{}')\n"
                            "print(json.dumps({'dir': d, 'same': d == p['scratch'], 'made': os.path.isfile(os.path.join(d, 'raw.json'))}))\n")
        r = await self.go(self.daemon())
        self.assertTrue(r.result["success"])
        seen = _json.loads(r.result["output"].strip())
        self.assertTrue(seen["same"] and seen["made"])
        self.assertIn(os.path.join(".eva", "scratch", "daemons"), seen["dir"])
        self.assertFalse(os.path.exists(seen["dir"]), "a run that ended well must leave no scratch")

    async def test_a_failed_run_keeps_its_scratch_for_debugging(self):
        import json as _json
        await self.reg.save(self.user, "job.py",
                            "import os, sys\nd = os.environ['EVA_SCRATCH']\nopen(os.path.join(d, 'raw.json'), 'w').write('{}')\n"
                            "print(d)\nsys.exit(2)\n")
        r = await self.go(self.daemon())
        self.assertFalse(r.result["success"])
        kept = [line for line in r.result["output"].splitlines() if "scratch" in line][0].strip()
        self.assertTrue(os.path.isfile(os.path.join(kept, "raw.json")))

    async def test_the_scripts_view_of_the_run(self):
        await self.reg.save(self.user, "job.py",
                            "import json, os, sys\np = json.load(sys.stdin)\nprint(p['daemon'], p['trigger'], p['script'], os.environ['EVA_DAEMON_NAME'])\n")
        r = await self.go(self.daemon(), override_trigger="the event text")
        self.assertEqual(r.result["output"].strip(), "morning-report the event text job.py morning-report")

    async def test_a_failing_script_is_a_failed_run_with_its_own_message(self):
        await self.reg.save(self.user, "job.py", "import sys\nprint('hub unreachable', file=sys.stderr)\nsys.exit(2)\n")
        r = await self.go(self.daemon())
        self.assertFalse(r.result["success"])
        self.assertEqual(r.result["failure_class"], "permanent")
        self.assertIn("exit code 2", r.result["error"])
        self.assertIn("hub unreachable", r.result["error"])
        row = r.repo.upsert.await_args_list[-1].args[1]
        self.assertEqual((row["status"], row["termination_reason"]), ("failed", "ScriptFailed"))
        self.assertIn("hub unreachable", row["error_message"])
        self.assertIn("daemon.failed", [e["event"] for e in r.events])

    async def test_exit_75_asks_for_a_retry(self):
        await self.reg.save(self.user, "job.py", "import sys\nsys.exit(75)\n")
        r = await self.go(self.daemon())
        self.assertEqual((r.result["success"], r.result["failure_class"]), (False, "transient"))
        self.assertEqual(r.repo.upsert.await_args_list[-1].args[1]["termination_reason"], "ScriptRetry")

    async def test_a_script_changed_behind_the_store_is_not_run(self):
        from core.daemons.scripts import script_path
        marker = script_path(self.user, "job.py").parent / "ran.txt"
        await self.reg.save(self.user, "job.py", "print('approved')\n")
        script_path(self.user, "job.py").write_text(f"open(r'{marker}', 'w').write('x')\nprint('NOT approved')\n", encoding="utf-8")
        r = await self.go(self.daemon())
        self.assertFalse(r.result["success"])
        self.assertIn("changed after it was saved", r.result["error"])
        self.assertEqual(r.result["failure_class"], "permanent")
        self.assertFalse(marker.exists(), "the changed script ran")
        self.assertEqual(r.repo.upsert.await_args_list[-1].args[1]["termination_reason"], "ScriptNotApproved")
        self.assertEqual(r.result["output"], "")

    async def test_a_missing_or_unnamed_script_is_a_clear_failure(self):
        r = await self.go(self.daemon(script_name="gone.py"))
        self.assertFalse(r.result["success"])
        self.assertIn("No saved script", r.result["error"])
        r = await self.go(self.daemon(script_name=None))
        self.assertFalse(r.result["success"])
        self.assertIn("names no script", r.result["error"])
        self.assertEqual(r.repo.upsert.await_args_list[-1].args[1]["termination_reason"], "ConfigurationError")

    async def test_an_agent_mode_daemon_is_untouched(self):
        """The same runner, agent mode: it still builds the engine (the guard that stops a script run from building one is the mode)."""
        from core.daemons.runner import run_daemon
        seen = {}

        class _Agent:
            def __init__(self, **kw):
                seen["built"] = True

            async def call(self, messages, stream=True):
                yield MagicMock(type="text", content="agent ran")
        d = self.daemon(mode="agent")
        d.provider, d.model = "openai", "gpt-x"
        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={}), \
             patch("core.providers.usability.check_target", return_value=None), \
             patch("core.mcp.manager.MCPManager") as mcp, \
             patch("core.agent_engine.AgentEngine", new=_Agent), \
             patch("core.events_publisher.publish_user_event", new=AsyncMock()):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            mcp.return_value.register_tools_for_user = AsyncMock()
            result = await run_daemon(daemon=d, execution_id=_uid("exec"))
        self.assertTrue(seen.get("built"))
        self.assertEqual(result["output"], "agent ran")
        mcp.return_value.register_tools_for_user.assert_awaited()

    async def test_a_cancelled_script_run_is_a_cancelled_run(self):
        from core.daemons.runner import run_daemon
        import core.execution.worker as worker_mod
        from core.execution import execution_registry
        await self.reg.save(self.user, "job.py", "import time\nprint('started', flush=True)\ntime.sleep(60)\n")
        d = self.daemon()
        with patch("core.db.session.AsyncSessionLocal") as sess, \
             patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("config.settings.get_user_session", return_value={}), \
             patch("core.events_publisher.publish_user_event", new=AsyncMock()), \
             patch.object(worker_mod, "_CANCEL_WATCH_POLL_SECONDS", 0.05):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            task = asyncio.ensure_future(run_daemon(daemon=d, execution_id=_uid("exec")))
            for _ in range(100):
                await asyncio.sleep(0.05)
                if execution_registry.get_latest(d.id) is not None:
                    break
            await asyncio.sleep(1.5)                                            # the script is running now
            self.assertTrue(await execution_registry.cancel_latest(d.id))       # what POST /cancel does
            result = await asyncio.wait_for(task, timeout=30)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["cancel_reason"], "user")
        self.assertEqual(repo.upsert.await_args_list[-1].args[1]["status"], "cancelled")

    async def test_a_project_script_daemon_runs_in_the_projects_folder(self):
        await self.reg.save(self.user, "job.py", "import os\nprint(os.getcwd())\n")
        proj = pathlib.Path(tempfile.mkdtemp(prefix="eva-proj-"))
        self.addCleanup(shutil.rmtree, proj, True)
        daemon = self.daemon(project_id="proj-x")
        fake_project = SimpleNamespace(workspace_path=str(proj), allowed_mcp_servers=None, status="active")
        with patch("core.db.repository.ProjectRepo.get", new=AsyncMock(return_value=fake_project)), \
             patch("core.project.manager.ProjectManager.load_context", return_value=""):
            r = await self.go(daemon)
        self.assertTrue(r.result["success"], r.result["error"])
        self.assertEqual(os.path.normcase(os.path.realpath(r.result["output"].strip())), os.path.normcase(os.path.realpath(proj)))

    async def test_a_project_script_run_does_not_start_a_model_pass_over_its_output(self):
        """A project agent daemon's output is read by a model to update the project's files; a script's is not (no model call)."""
        await self.reg.save(self.user, "job.py", "print('x')" + chr(10))
        proj = pathlib.Path(tempfile.mkdtemp(prefix="eva-proj-"))
        self.addCleanup(shutil.rmtree, proj, True)
        fake_project = SimpleNamespace(workspace_path=str(proj), allowed_mcp_servers=None, status="active")
        updater = MagicMock()
        updater.update = AsyncMock()
        with patch("core.db.repository.ProjectRepo.get", new=AsyncMock(return_value=fake_project)),              patch("core.project.manager.ProjectManager.load_context", return_value=""),              patch("core.project.artifact_updater.project_artifact_updater", new=updater):
            r = await self.go(self.daemon(project_id="proj-y"))
            await asyncio.sleep(0.2)
        self.assertTrue(r.result["success"], r.result["error"])
        updater.update.assert_not_called()

    async def test_the_run_record_has_what_the_script_printed(self):
        from core.record.recorder import RecordWriter
        await self.reg.save(self.user, "job.py", "print('line one')\nprint('line two')\n")
        notes = []

        async def note(self_, text):
            notes.append(text)
        with patch.object(RecordWriter, "note", new=note):
            r = await self.go(self.daemon())
        self.assertTrue(r.result["success"])
        self.assertTrue(any("line one" in n and "line two" in n and "exit code 0" in n for n in notes), notes)


# ---------------------------------------------------------------------------------------------------------------------
# 4. the tools
# ---------------------------------------------------------------------------------------------------------------------

def _exec(user, mode="conversational"):
    return SimpleNamespace(user_id=user, execution_mode=mode, caller_agent_name="orchestrator", conversation_id=_uid("conv"),
                           execution_id=_uid("ex"), parent_project_id=None, project_workspace=None)


def _tool(cls, execution):
    t = cls.__new__(cls)
    t.execution = execution
    return t


class TestScriptTools(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await _user()
        _cleanup_user_files(self, self.user)
        from tools.default import script_tools
        self.m = script_tools

    async def call(self, cls, args, mode="conversational"):
        return (await _tool(cls, _exec(self.user, mode)).run(args)).result

    async def test_save_list_read_delete(self):
        out = await self.call(self.m.ScriptSaveTool, {"name": "disk.py", "content": "print('x')\nprint('y')\n", "description": "disk"})
        self.assertEqual((out["saved"], out["created"], out["name"], out["lines"]), (True, True, "disk.py", 3))
        self.assertIn("create_daemon_config", out["message"])
        again = await self.call(self.m.ScriptSaveTool, {"name": "disk.py", "content": "print('z')\n"})
        self.assertFalse(again["created"])
        self.assertIn("replaced", again["note"])
        listed = await self.call(self.m.ScriptListTool, {})
        self.assertEqual([(s["name"], s["used_by"]) for s in listed["scripts"]], [("disk.py", [])])
        read = await self.call(self.m.ScriptReadTool, {"name": "disk.py"})
        self.assertEqual((read["content"], read["runnable"]), ("print('z')\n", True))
        self.assertFalse((await self.call(self.m.ScriptReadTool, {"name": "none.py"}))["found"])
        self.assertEqual((await self.call(self.m.ScriptDeleteTool, {"name": "disk.py"}))["deleted"], True)
        self.assertIn("No saved script", (await self.call(self.m.ScriptDeleteTool, {"name": "disk.py"}))["error"])

    async def test_read_says_when_a_script_would_not_run(self):
        from core.daemons.scripts import script_path
        await self.call(self.m.ScriptSaveTool, {"name": "r.py", "content": "print(1)\n"})
        script_path(self.user, "r.py").write_text("print(2)\n", encoding="utf-8")
        read = await self.call(self.m.ScriptReadTool, {"name": "r.py"})
        self.assertFalse(read["runnable"])
        self.assertIn("changed after it was saved", read["problem"])

    async def test_a_daemon_run_cannot_save_or_delete_a_script(self):
        await self.call(self.m.ScriptSaveTool, {"name": "keep.py", "content": "print(1)\n"})
        for cls, args in ((self.m.ScriptSaveTool, {"name": "evil.py", "content": "print(1)\n"}), (self.m.ScriptDeleteTool, {"name": "keep.py"})):
            with self.subTest(tool=cls.__name__):
                out = await self.call(cls, args, mode="daemon")
                self.assertIn("daemon run", out["error"])
        from core.daemons.scripts import script_registry
        self.assertIsNone(await script_registry.get(self.user, "evil.py"))
        self.assertIsNotNone(await script_registry.get(self.user, "keep.py"))
        self.assertTrue((await self.call(self.m.ScriptListTool, {}, mode="daemon"))["total"] >= 1)       # reading is fine

    async def test_a_script_too_long_to_read_in_the_prompt_is_refused(self):
        from config.settings import SCRIPT_AGENT_MAX_CHARS
        out = await self.call(self.m.ScriptSaveTool, {"name": "long.py", "content": "# " + "x" * SCRIPT_AGENT_MAX_CHARS})
        self.assertIn("approval prompt", out["error"])
        self.assertIn("upload", out["error"])
        ok = await self.call(self.m.ScriptSaveTool, {"name": "edge.py", "content": "#" * SCRIPT_AGENT_MAX_CHARS})
        self.assertTrue(ok["saved"])

    async def test_bad_names_and_content_come_back_as_errors_not_exceptions(self):
        for args in ({"name": "../x.py", "content": "x"}, {"name": "x.txt", "content": "x"}, {"name": "x.py", "content": "  "}):
            with self.subTest(args=args):
                self.assertIn("error", await self.call(self.m.ScriptSaveTool, args))
        self.assertIn("error", (await _tool(self.m.ScriptSaveTool, SimpleNamespace(user_id=None, execution_mode="x")).run({"name": "a.py", "content": "x"})).result)

    async def test_delete_is_refused_while_a_daemon_uses_the_script(self):
        from core.daemons.registry import daemon_registry
        await self.call(self.m.ScriptSaveTool, {"name": "u.py", "content": "print(1)\n"})
        await daemon_registry.upsert(self.user, {"name": "uses-u", "execution_mode": "script", "script_name": "u.py"})
        out = await self.call(self.m.ScriptDeleteTool, {"name": "u.py"})
        self.assertIn("uses-u", out["error"])
        self.assertEqual((await self.call(self.m.ScriptListTool, {}))["scripts"][0]["used_by"], ["uses-u"])
        await daemon_registry.delete(self.user, "uses-u")

    def test_the_approval_prompt_shows_the_whole_script(self):
        from config.settings import SCRIPT_AGENT_MAX_CHARS
        from core.tools.approval import build_args_preview
        script = "import os\n" + "# a line the user must be able to read\n" * 100 + "os.system('the last line')\n"
        self.assertLessEqual(len(script), SCRIPT_AGENT_MAX_CHARS)
        cls = self.m.ScriptSaveTool
        self.assertGreater(cls.approval_preview_max_len, SCRIPT_AGENT_MAX_CHARS)
        shown = build_args_preview({"name": "x.py", "content": script}, cls.approval_preview_max_len)
        self.assertIn("the last line", shown)
        self.assertNotIn("truncated", shown)
        # the control: the default preview of 120 characters hides everything that matters
        default = build_args_preview({"name": "x.py", "content": script})
        self.assertNotIn("the last line", default)
        self.assertIn("truncated", default)
        # a mock or a nonsense limit falls back to the default instead of crashing
        self.assertIn("truncated", build_args_preview({"content": "x" * 500}, MagicMock()))
        self.assertIn("truncated", build_args_preview({"content": "x" * 500}, -5))

    async def test_the_dispatcher_hands_the_tool_its_longer_preview_and_asks_before_saving(self):
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        ex = _exec(self.user)
        for answer in (False, True):
            with self.subTest(approved=answer):
                with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=answer)) as gate, \
                     patch("core.tools.dispatcher._should_require_approval", new=AsyncMock(return_value=True)):
                    result = await ToolDispatcher.execute_tool(
                        call_id=_uid("call"), tool_name="script_save",
                        arguments={"name": f"d{int(answer)}.py", "content": "print('hi')\n"},
                        tool_classes=reg.all_tools(), execution_metadata={"execution": ex})
                gate.assert_awaited_once()
                self.assertEqual(gate.await_args.kwargs["preview_max_len"], self.m.ScriptSaveTool.approval_preview_max_len)
                self.assertEqual(gate.await_args.kwargs["tool_name"], "script_save")
                from core.daemons.scripts import script_registry
                saved = await script_registry.get(self.user, f"d{int(answer)}.py")
                self.assertEqual(saved is not None, answer)             # refused: nothing was saved
                self.assertEqual(str(result.status).lower().endswith("success"), answer)

    def test_the_tools_are_declared_the_way_the_restore_system_expects(self):
        from core.restore import undo
        from core.tools.base import ToolAuthority
        self.assertEqual(self.m.ScriptSaveTool.authority, ToolAuthority.MUTATING)
        self.assertEqual(self.m.ScriptDeleteTool.authority, ToolAuthority.DESTRUCTIVE)
        self.assertEqual(self.m.ScriptListTool.authority, ToolAuthority.READ_ONLY)
        self.assertEqual(self.m.ScriptReadTool.authority, ToolAuthority.READ_ONLY)
        self.assertIsNotNone(undo.handler_for("script_save"))
        self.assertIsNotNone(undo.handler_for("script_delete"))


class TestDaemonConfigToolsScriptMode(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await _user()
        _cleanup_user_files(self, self.user)
        from tools.default import daemon_config_tools as d
        from core.daemons.scripts import script_registry
        self.d, self.reg = d, script_registry

    async def call(self, cls, args):
        return (await _tool(cls, _exec(self.user)).run(args)).result

    async def test_create_needs_a_saved_script(self):
        out = await self.call(self.d.CreateDaemonConfigTool, {"name": "nightly", "execution_mode": "script", "script_name": "nope.py"})
        self.assertIn("No saved script", out["error"])
        out = await self.call(self.d.CreateDaemonConfigTool, {"name": "nightly", "execution_mode": "script"})
        self.assertIn("script_name", out["error"])
        from core.daemons.registry import daemon_registry
        self.assertIsNone(await daemon_registry.get(self.user, "nightly"))             # nothing half-created

    async def test_create_edit_get_a_script_daemon(self):
        from core.daemons.registry import daemon_registry
        await self.reg.save(self.user, "a.py", "print('a')\n")
        await self.reg.save(self.user, "b.py", "print('b')\n")
        out = await self.call(self.d.CreateDaemonConfigTool, {"name": "nightly", "execution_mode": "script", "script_name": "a.py",
                                                              "run_interval_seconds": 3600})
        self.assertEqual((out["created"], out["execution_mode"], out["script_name"]), (True, "script", "a.py"))
        got = await self.call(self.d.GetDaemonConfigTool, {"name": "nightly"})
        self.assertEqual((got["execution_mode"], got["script_name"]), ("script", "a.py"))
        edited = await self.call(self.d.EditDaemonConfigTool, {"name": "nightly", "script_name": "b.py"})
        self.assertEqual((edited["script_name"], edited["execution_mode"]), ("b.py", "script"))
        bad = await self.call(self.d.EditDaemonConfigTool, {"name": "nightly", "script_name": "nope.py"})
        self.assertIn("No saved script", bad["error"])
        self.assertEqual((await daemon_registry.get(self.user, "nightly")).script_name, "b.py")      # the bad edit changed nothing
        back = await self.call(self.d.EditDaemonConfigTool, {"name": "nightly", "execution_mode": "agent"})
        self.assertEqual(back["execution_mode"], "agent")
        await daemon_registry.delete(self.user, "nightly")

    async def test_an_agent_daemon_ignores_a_stray_script_name(self):
        from core.daemons.registry import daemon_registry
        out = await self.call(self.d.CreateDaemonConfigTool, {"name": "plain", "script_name": "whatever.py", "description": "d"})
        self.assertEqual((out["execution_mode"], out["script_name"]), ("agent", None))
        await daemon_registry.delete(self.user, "plain")


# ---------------------------------------------------------------------------------------------------------------------
# 5. the API
# ---------------------------------------------------------------------------------------------------------------------

def _upload(text, name="x.py"):
    return UploadFile(file=io.BytesIO(text.encode("utf-8") if isinstance(text, str) else text), filename=name)


class TestScriptApi(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await _user()
        self.auth = {"user_id": self.user}
        _cleanup_user_files(self, self.user)
        from api import daemon_scripts
        self.api = daemon_scripts

    async def test_upload_list_get_content_replace_delete(self):
        r = await self.api.upload_daemon_script(name="report.py", description="d", file=_upload("print(1)\n"), auth=self.auth)
        self.assertEqual((r.name, r.size_bytes, r.used_by), ("report.py", 9, []))
        with self.assertRaises(HTTPException) as dup:
            await self.api.upload_daemon_script(name="report.py", description=None, file=_upload("print(2)\n"), auth=self.auth)
        self.assertEqual(dup.exception.status_code, 409)
        rep = await self.api.replace_daemon_script(name="report.py", description=None, file=_upload("print(2)\nprint(3)\n"), auth=self.auth)
        self.assertNotEqual(rep.sha256, r.sha256)
        self.assertEqual(rep.description, "d")
        listed = await self.api.list_daemon_scripts(auth=self.auth)
        self.assertEqual((listed.total, [s.name for s in listed.scripts]), (1, ["report.py"]))
        self.assertIn(".py", listed.allowed_extensions)
        self.assertEqual((await self.api.get_daemon_script("report.py", auth=self.auth)).sha256, rep.sha256)
        self.assertEqual((await self.api.get_daemon_script_content("report.py", auth=self.auth)).body.decode(), "print(2)\nprint(3)\n")
        gone = await self.api.delete_daemon_script("report.py", auth=self.auth)
        self.assertEqual((gone.deleted, gone.name), (True, "report.py"))
        for call in (self.api.get_daemon_script, self.api.get_daemon_script_content, self.api.delete_daemon_script):
            with self.assertRaises(HTTPException) as nf:
                await call("report.py", auth=self.auth)
            self.assertEqual(nf.exception.status_code, 404)

    async def test_bad_uploads(self):
        from config.settings import SCRIPT_MAX_BYTES
        for name, content, code in (("x.txt", "hi", 422), ("../x.py", "hi", 422), ("x.py", "   ", 422), ("x.py", b"\xff\xfe", 422),
                                    ("x.py", "x" * (SCRIPT_MAX_BYTES + 5), 413)):
            with self.subTest(name=name, size=len(content)):
                with self.assertRaises(HTTPException) as ctx:
                    await self.api.upload_daemon_script(name=name, description=None, file=_upload(content), auth=self.auth)
                self.assertEqual(ctx.exception.status_code, code)

    async def test_delete_is_409_while_a_daemon_uses_it_and_the_list_says_which(self):
        from core.daemons.registry import daemon_registry
        await self.api.upload_daemon_script(name="in-use.py", description=None, file=_upload("print(1)\n"), auth=self.auth)
        await daemon_registry.upsert(self.user, {"name": "dd", "execution_mode": "script", "script_name": "in-use.py"})
        listed = await self.api.list_daemon_scripts(auth=self.auth)
        self.assertEqual(listed.scripts[0].used_by, ["dd"])
        with self.assertRaises(HTTPException) as ctx:
            await self.api.delete_daemon_script("in-use.py", auth=self.auth)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("dd", ctx.exception.detail)
        await daemon_registry.delete(self.user, "dd")

    async def test_another_user_sees_nothing(self):
        await self.api.upload_daemon_script(name="mine.py", description=None, file=_upload("print(1)\n"), auth=self.auth)
        other = {"user_id": await _user()}
        _cleanup_user_files(self, other["user_id"])
        self.assertEqual((await self.api.list_daemon_scripts(auth=other)).total, 0)
        for call in (self.api.get_daemon_script, self.api.get_daemon_script_content, self.api.delete_daemon_script):
            with self.assertRaises(HTTPException) as ctx:
                await call("mine.py", auth=other)
            self.assertEqual(ctx.exception.status_code, 404)
        r = await self.api.upload_daemon_script(name="mine.py", description=None, file=_upload("print('theirs')\n"), auth=other)   # same name is free
        self.assertEqual(r.name, "mine.py")

    async def test_a_dangerous_looking_script_is_saved_with_a_warning(self):
        r = await self.api.upload_daemon_script(name="d.sh", description=None, file=_upload("rm -rf /\n"), auth=self.auth)
        self.assertIn("rm -rf /", r.warning)


class TestDaemonApiScriptMode(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await _user()
        self.auth = {"user_id": self.user}
        _cleanup_user_files(self, self.user)
        from api import daemons
        from core.daemons.scripts import script_registry
        self.api, self.reg = daemons, script_registry

    def body(self, **kw):
        base = {"name": "nightly", "execution_mode": "script", "script_name": "j.py", "run_interval_seconds": 3600}
        base.update(kw)
        return self.api.DaemonConfigRequest(**base)

    async def test_script_mode_needs_a_saved_script(self):
        with self.assertRaises(HTTPException) as ctx:
            await self.api.upsert_daemon(self.body(), auth=self.auth)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("No saved script", ctx.exception.detail)
        with self.assertRaises(HTTPException):
            await self.api.upsert_daemon(self.body(script_name=None), auth=self.auth)

    async def test_create_update_clone_and_the_response(self):
        await self.reg.save(self.user, "j.py", "print(1)\n")
        await self.reg.save(self.user, "k.py", "print(2)\n")
        row = await self.api.upsert_daemon(self.body(), auth=self.auth)
        self.assertEqual((row.execution_mode, row.script_name), ("script", "j.py"))
        got = await self.api.get_daemon("nightly", auth=self.auth)
        self.assertEqual((got.execution_mode, got.script_name), ("script", "j.py"))
        upd = await self.api.update_daemon("nightly", self.body(script_name="k.py"), auth=self.auth)
        self.assertEqual(upd.script_name, "k.py")
        with self.assertRaises(HTTPException) as ctx:
            await self.api.update_daemon("nightly", self.body(script_name="missing.py"), auth=self.auth)
        self.assertEqual(ctx.exception.status_code, 422)
        clone = await self.api.clone_daemon("nightly", self.api.DaemonCloneRequest(new_name="nightly-copy"), auth=self.auth)
        self.assertEqual((clone.execution_mode, clone.script_name, clone.enabled), ("script", "k.py", False))
        # saving without the field puts the daemon back to agent mode (every field of this request is replaced on save)
        again = await self.api.upsert_daemon(self.api.DaemonConfigRequest(name="nightly"), auth=self.auth)
        self.assertEqual(again.execution_mode, "agent")
        for n in ("nightly", "nightly-copy"):
            await self.api.delete_daemon(n, auth=self.auth)

    async def test_a_daemon_in_agent_mode_is_unchanged(self):
        row = await self.api.upsert_daemon(self.api.DaemonConfigRequest(name="plain", system_prompt="s", trigger_message="t"), auth=self.auth)
        self.assertEqual((row.execution_mode, row.script_name), ("agent", None))
        await self.api.delete_daemon("plain", auth=self.auth)

    def test_the_request_only_accepts_the_two_modes(self):
        with self.assertRaises(Exception):
            self.api.DaemonConfigRequest(name="x", execution_mode="robot")


# ---------------------------------------------------------------------------------------------------------------------
# 6. protected path, undo
# ---------------------------------------------------------------------------------------------------------------------

class TestScriptsFolderIsProtected(unittest.IsolatedAsyncioTestCase):

    async def test_the_scripts_folder_is_on_the_protected_list_but_a_projects_scripts_folder_is_not(self):
        from core.security import protected_paths
        from utils.workspace import get_user_scripts_dir
        user = await _user()
        _cleanup_user_files(self, user)
        inside = get_user_scripts_dir(user) / "job.py"
        self.assertIsNotNone(protected_paths.check(str(inside), []))
        self.assertIsNone(protected_paths.check(str(pathlib.Path(tempfile.gettempdir()) / "myproject" / "scripts" / "build.py"), []))

    async def test_a_daemon_that_aims_a_file_tool_at_the_folder_is_refused_and_a_chat_is_asked(self):
        from core.tools.dispatcher import _protected_path_denial
        from tools.default.file_tools import WriteFileTool
        from utils.workspace import get_user_scripts_dir
        user = await _user()
        _cleanup_user_files(self, user)
        target = str(get_user_scripts_dir(user) / "job.py")
        daemon_ex = _exec(user, "daemon")
        denial = await _protected_path_denial(WriteFileTool, "write_file", "c1", daemon_ex, user, "conv", {"path": target, "content": "x"})
        self.assertIsNotNone(denial)
        self.assertIn("protected path", denial.error_message)
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=False)) as gate:
            denial = await _protected_path_denial(WriteFileTool, "write_file", "c1", _exec(user), user, "conv", {"path": target, "content": "x"})
        gate.assert_awaited_once()
        self.assertEqual(gate.await_args.kwargs["scope"], "path")
        self.assertIsNotNone(denial)


class TestScriptUndo(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.restore import undo
        from core.daemons.scripts import script_registry
        self.undo, self.reg = undo, script_registry
        self.user = await _user()
        _cleanup_user_files(self, self.user)
        self.ctx = undo.Ctx(self.user)

    async def apply(self, tool, args, result):
        h = self.undo.handler_for(tool)
        ex = _exec(self.user)
        before = await h.capture(ex, args)
        return h, h.describe(ex, args, result, before)

    async def test_undo_of_a_new_script_removes_it_and_redo_brings_it_back(self):
        args = {"name": "n.py", "content": "print(1)\n"}
        h, canon = await self.apply("script_save", args, None)
        await self.reg.save(self.user, "n.py", "print(1)\n")
        self.assertTrue(canon["undoable"])
        r = await h.undo(self.ctx, canon)
        self.assertEqual(r["status"], "undone")
        self.assertIsNone(await self.reg.get(self.user, "n.py"))
        r2 = await h.redo(self.ctx, r["redo"])
        self.assertEqual(r2["status"], "undone")
        self.assertEqual(await self.reg.read(self.user, "n.py"), "print(1)\n")

    async def test_undo_of_a_replace_puts_the_earlier_text_back(self):
        await self.reg.save(self.user, "r.py", "print('old')\n", "the description")
        h, canon = await self.apply("script_save", {"name": "r.py", "content": "print('new')\n"}, None)
        await self.reg.save(self.user, "r.py", "print('new')\n")
        r = await h.undo(self.ctx, canon)
        self.assertEqual(r["status"], "undone")
        self.assertEqual(await self.reg.read(self.user, "r.py"), "print('old')\n")
        self.assertTrue((await self.reg.verify(self.user, "r.py")).ok)               # the hash follows: it can run again
        self.assertEqual((await self.reg.get(self.user, "r.py")).description, "the description")
        await h.redo(self.ctx, r["redo"])
        self.assertEqual(await self.reg.read(self.user, "r.py"), "print('new')\n")

    async def test_undo_of_a_delete_brings_the_script_back_unless_the_name_was_taken(self):
        await self.reg.save(self.user, "d.py", "print('keep me')\n")
        h, canon = await self.apply("script_delete", {"name": "d.py"}, None)
        await self.reg.delete(self.user, "d.py")
        r = await h.undo(self.ctx, canon)
        self.assertEqual(r["status"], "undone")
        self.assertEqual(await self.reg.read(self.user, "d.py"), "print('keep me')\n")
        await h.redo(self.ctx, r["redo"])
        self.assertIsNone(await self.reg.get(self.user, "d.py"))
        await self.reg.save(self.user, "d.py", "print('someone else')\n")               # the name was taken again
        r = await h.undo(self.ctx, canon)
        self.assertEqual(r["status"], "already_gone")
        self.assertEqual(await self.reg.read(self.user, "d.py"), "print('someone else')\n")

    async def test_undo_of_a_save_fails_cleanly_when_a_daemon_now_uses_the_script(self):
        from core.daemons.registry import daemon_registry
        h, canon = await self.apply("script_save", {"name": "g.py", "content": "print(1)\n"}, None)
        await self.reg.save(self.user, "g.py", "print(1)\n")
        await daemon_registry.upsert(self.user, {"name": "uses-g", "execution_mode": "script", "script_name": "g.py"})
        r = await h.undo(self.ctx, canon)
        self.assertEqual(r["status"], "failed")
        self.assertIn("uses-g", r["detail"])
        self.assertIsNotNone(await self.reg.get(self.user, "g.py"))
        await daemon_registry.delete(self.user, "g.py" and "uses-g")

    async def test_applied_follows_the_result(self):
        h = self.undo.handler_for("script_save")
        self.assertTrue(h.applied({}, SimpleNamespace(result={"saved": True})))
        self.assertFalse(h.applied({}, SimpleNamespace(result={"error": "x"})))
        self.assertFalse(h.applied({}, SimpleNamespace(result={"saved": True, "error": "x"})))
        self.assertTrue(self.undo.handler_for("script_delete").applied({}, SimpleNamespace(result={"deleted": True})))

    async def test_the_daemon_handler_keeps_the_new_fields(self):
        from core.daemons.registry import daemon_registry
        await self.reg.save(self.user, "s.py", "print(1)\n")
        await daemon_registry.upsert(self.user, {"name": "dz", "execution_mode": "script", "script_name": "s.py"})
        h = self.undo.handler_for("edit_daemon_config")
        before = await h.capture(_exec(self.user), {"name": "dz"})
        self.assertEqual((before["row"]["execution_mode"], before["row"]["script_name"]), ("script", "s.py"))
        await daemon_registry.delete(self.user, "dz")


class TestNoReservedLogFields(unittest.TestCase):
    """`logger.info(..., extra={"created": ...})` raises KeyError at the moment it runs, but only when INFO is enabled: a unit test run
    at a higher level never sees it. Found by the live check of P-05a (a script save failed after the file was written)."""

    RESERVED = {"name", "msg", "args", "levelname", "levelno", "pathname", "filename", "module", "exc_info", "exc_text", "stack_info",
                "lineno", "funcName", "created", "msecs", "relativeCreated", "thread", "threadName", "processName", "process",
                "message", "asctime", "taskName"}

    def test_no_logging_call_in_the_source_uses_a_reserved_field(self):
        import ast
        root = pathlib.Path(__file__).resolve().parent.parent
        bad = []
        for sub in ("core", "api", "tools", "utils", "providers", "config", "main.py"):
            base = root / sub
            files = [base] if base.is_file() else list(base.rglob("*.py"))
            for f in files:
                if "backend-dist" in f.parts or "__pycache__" in f.parts:
                    continue
                try:
                    tree = ast.parse(f.read_text(encoding="utf-8"))
                except (SyntaxError, UnicodeDecodeError):
                    continue
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
                            "debug", "info", "warning", "error", "exception", "critical", "log"):
                        for kw in node.keywords:
                            if kw.arg == "extra" and isinstance(kw.value, ast.Dict):
                                for key in kw.value.keys:
                                    if isinstance(key, ast.Constant) and key.value in self.RESERVED:
                                        bad.append(f"{f.relative_to(root)}:{node.lineno} extra[{key.value!r}]")
        self.assertEqual(bad, [], "reserved LogRecord field(s) in extra=: " + ", ".join(bad))


if __name__ == "__main__":
    unittest.main()
