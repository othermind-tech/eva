"""
GET /daemons/{name}/runs/last: what the daemon's latest run (or its latest failed / cancelled / completed one) did, read from the
run's record; and the per-run trim of a daemon's run folders.

A daemon can run every minute, so only the newest runs are kept. What these pin:
  1. the projection of a real run record (trigger, model call, tool call and result, note, error, approval), bounded and careful
  2. the endpoint picks the right run (any / failed / cancelled / completed), 404s cleanly, is scoped to the owner, and says when a
     run's record is gone
  3. a real script run and a real cancelled run, end to end through run_daemon, read back through the endpoint
  4. the trim: a daemon's run folders are cut to the newest 50 after every run, failed runs younger than 30 days are kept, and one
     daemon's trim never touches another's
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
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from core.db.models import User
from core.db.session import AsyncSessionLocal


def _uid(prefix="lr"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _make_user():
    u = _uid("u")
    async with AsyncSessionLocal() as db:
        db.add(User(id=u, email=f"{u}@test.local", username=u, password_hash="x"))
        await db.commit()
    return u


def _cleanup(test, user_id):
    from core.record import layout
    from utils.workspace import get_user_root
    test.addCleanup(shutil.rmtree, get_user_root(user_id), True)
    test.addCleanup(shutil.rmtree, layout.root() / user_id, True)


async def _write_run(user, daemon_id, run_id, *, text="done", tool=("write_file", {"path": "a.txt", "content": "x"}, {"ok": True}),
                     error=None, note=None, gate=None):
    from core.record.recorder import RecordWriter
    w = RecordWriter.for_daemon_run(user, daemon_id, run_id, execution_id=run_id)
    await w.user_message("go now", subtype="daemon_trigger")
    await w.model_call({"step": 0, "provider": "p", "model": "m", "text": None, "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                        "tool_calls": [{"id": "c1", "name": tool[0], "arguments": tool[1]}]})
    await w.tool_results([], [(SimpleNamespace(call_id="c1", tool_name=tool[0], arguments=tool[1]), tool[2])])
    await w.model_call({"step": 1, "provider": "p", "model": "m", "text": text, "usage": {"prompt_tokens": 20, "completion_tokens": 5}})
    if note:
        await w.note(note)
    if gate:
        await w.event("gate", gate)
    if error:
        await w.event("error", {"message": error})
    return w


class TestProjection(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await _make_user()
        _cleanup(self, self.user)
        self.daemon = _uid("d")

    async def test_a_run_becomes_a_short_list_of_steps(self):
        from core.record import daemon_run
        await _write_run(self.user, self.daemon, "r1", text="all done", note="Script 'x.py' finished (exit code 0).",
                         gate={"event": "resolved", "tool_name": "write_file", "scope": "tool", "approved": True, "approval_token": "SECRET-TOKEN"},
                         error="it broke")
        out = daemon_run.describe(self.user, self.daemon, "r1")
        self.assertTrue(out["record_available"])
        self.assertFalse(out["truncated"])
        types = [s["type"] for s in out["steps"]]
        self.assertEqual(types[0], "trigger")
        self.assertIn("model", types)
        self.assertIn("tool", types)
        self.assertEqual(types.count("model"), 2)
        for t in ("note", "approval", "error"):
            self.assertIn(t, types)
        by = {s["type"]: s for s in out["steps"]}
        self.assertEqual(by["trigger"]["text"], "go now")
        tool = next(s for s in out["steps"] if s["type"] == "tool")
        self.assertEqual((tool["tool"], tool["ok"]), ("write_file", True))
        self.assertIn("a.txt", tool["arguments"])
        model_with_calls = next(s for s in out["steps"] if s["type"] == "model" and s["tool_calls"])
        self.assertEqual(model_with_calls["tool_calls"][0]["tool"], "write_file")
        self.assertEqual(model_with_calls["tokens"], {"prompt": 10, "completion": 2})
        last_model = [s for s in out["steps"] if s["type"] == "model"][-1]
        self.assertEqual(last_model["text"], "all done")
        self.assertEqual(by["note"]["text"], "Script 'x.py' finished (exit code 0).")
        self.assertEqual(by["error"]["text"], "it broke")
        self.assertEqual((by["approval"]["tool_name"], by["approval"]["approved"]), ("write_file", True))
        self.assertNotIn("SECRET-TOKEN", str(out))                       # the approval token is not part of what is shown
        self.assertEqual([s["seq"] for s in out["steps"]], sorted(s["seq"] for s in out["steps"]))

    async def test_a_run_with_no_record_says_so(self):
        from core.record import daemon_run
        out = daemon_run.describe(self.user, self.daemon, "never-written")
        self.assertEqual(out, {"record_available": False, "steps": [], "truncated": False, "records_total": 0})

    async def test_long_texts_are_clipped_and_the_whole_answer_is_capped(self):
        from core.record import daemon_run
        # long, but not so long that the whole step is dropped by the total cap: each text is clipped on its own
        await _write_run(self.user, self.daemon, "big", text="y" * 5000, tool=("shell", {"cmd": ["echo"]}, {"ok": True, "output": "z" * 5000}))
        out = daemon_run.describe(self.user, self.daemon, "big")
        model = [s for s in out["steps"] if s["type"] == "model"][-1]
        tool = next(s for s in out["steps"] if s["type"] == "tool")
        self.assertEqual(len(model["text"]), daemon_run.MAX_TEXT_CHARS)
        self.assertTrue(model["text"].endswith("…"))
        self.assertEqual(len(tool["result"]), daemon_run.MAX_TEXT_CHARS)
        self.assertTrue(tool["result"].endswith("…"))
        self.assertFalse(out["truncated"])
        # one step bigger than the whole cap does not blow the answer up either: it is cut and the answer says so
        await _write_run(self.user, self.daemon, "huge", text="y" * 500000)
        out = daemon_run.describe(self.user, self.daemon, "huge")
        self.assertLessEqual(len(str(out["steps"])), daemon_run.MAX_TOTAL_CHARS + 2000)
        # many steps: the answer stops at the cap and says so
        w = await _write_run(self.user, self.daemon, "many")
        for i in range(300):
            await w.note(f"note {i} " + "n" * 200)
        out = daemon_run.describe(self.user, self.daemon, "many")
        self.assertTrue(out["truncated"])
        self.assertLessEqual(len(out["steps"]), daemon_run.MAX_STEPS)
        self.assertGreater(out["records_total"], len(out["steps"]))

    async def test_a_result_that_touched_a_protected_file_is_left_out_and_credentials_are_masked(self):
        from core.record import daemon_run
        await _write_run(self.user, self.daemon, "prot", tool=("read_file", {"path": "C:/proj/.env"}, {"ok": True, "content": "API_KEY=hunter2"}))
        out = daemon_run.describe(self.user, self.daemon, "prot")
        tool = next(s for s in out["steps"] if s["type"] == "tool")
        self.assertNotIn("hunter2", str(out))
        self.assertIn("left out", tool["result"])
        with patch("core.security.known_secrets.mask_text", side_effect=lambda t: t.replace("sk-live-123", "[masked]")):
            await _write_run(self.user, self.daemon, "mask", text="the key is sk-live-123")
            out = daemon_run.describe(self.user, self.daemon, "mask")
        self.assertNotIn("sk-live-123", str(out))
        self.assertIn("[masked]", str(out))

    async def test_a_users_own_protected_pattern_applies(self):
        from core.record import daemon_run
        await _write_run(self.user, self.daemon, "own", tool=("read_file", {"path": "C:/proj/notes/private.txt"}, {"ok": True, "content": "secret stuff"}))
        self.assertIn("secret stuff", str(daemon_run.describe(self.user, self.daemon, "own")))
        out = daemon_run.describe(self.user, self.daemon, "own", ["**/private.txt"])
        self.assertNotIn("secret stuff", str(out))


class TestEndpoint(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.daemons.registry import daemon_registry
        self.reg = daemon_registry
        self.user = await _make_user()
        _cleanup(self, self.user)
        self.row = await self.reg.upsert(self.user, {"name": "nightly", "description": "d", "trigger_message": "t", "system_prompt": "s",
                                                     "tools": [], "max_steps": 3})
        self.auth = {"user_id": self.user}
        from core.db.repository import ExecutionMetricsRepo
        self.repo = ExecutionMetricsRepo

    async def asyncTearDown(self):
        await self.reg.delete(self.user, "nightly")

    async def run_row(self, run_id, status, minutes_ago, **extra):
        from datetime import datetime, timedelta, timezone
        async with AsyncSessionLocal() as db:
            await self.repo.upsert(db, {
                "execution_id": run_id, "conversation_id": self.row.id, "user_id": self.user, "status": status,
                "triggered_by": "daemon", "daemon_name": "nightly", "duration_ms": 120,
                "created_at": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
                "completed_at": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago), **extra})
        await _write_run(self.user, self.row.id, run_id, text=f"result of {run_id}")

    async def call(self, outcome="any", name="nightly", auth=None):
        from api.daemons import get_last_daemon_run
        return await get_last_daemon_run(name, outcome=outcome, auth=auth or self.auth)

    async def test_the_default_is_the_most_recent_run_whatever_its_outcome(self):
        await self.run_row("old-ok", "completed", 30)
        await self.run_row("old-fail", "failed", 20, termination_reason="ScriptFailed", error_message="exit code 2")
        await self.run_row("newest-ok", "completed", 1)
        d = await self.call()
        self.assertEqual((d.execution_id, d.status, d.daemon_name, d.execution_mode), ("newest-ok", "completed", "nightly", "agent"))
        self.assertTrue(d.record_available)
        self.assertIn("result of newest-ok", str(d.steps))
        self.assertNotIn("result of old-fail", str(d.steps))              # one run per call

    async def test_outcome_finds_the_run_that_failed_after_later_runs_succeeded(self):
        await self.run_row("fail-1", "failed", 20, termination_reason="ScriptFailed", error_message="exit code 2")
        await self.run_row("cancel-1", "cancelled", 15, termination_reason="ApprovalRejected", error_message="Cancelled: you rejected 'x'.")
        await self.run_row("ok-1", "completed", 5)
        await self.run_row("ok-2", "completed", 1)
        failed = await self.call("failed")
        self.assertEqual((failed.execution_id, failed.status, failed.termination_reason, failed.error_message),
                         ("fail-1", "failed", "ScriptFailed", "exit code 2"))
        cancelled = await self.call("cancelled")
        self.assertEqual((cancelled.execution_id, cancelled.error_message), ("cancel-1", "Cancelled: you rejected 'x'."))
        self.assertEqual((await self.call("completed")).execution_id, "ok-2")
        self.assertEqual((await self.call("any")).execution_id, "ok-2")

    async def test_no_run_of_that_outcome_is_a_clean_404(self):
        with self.assertRaises(HTTPException) as ctx:
            await self.call()
        self.assertEqual(ctx.exception.status_code, 404)
        await self.run_row("only-ok", "completed", 1)
        with self.assertRaises(HTTPException) as ctx:
            await self.call("failed")
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertIn("failed run", ctx.exception.detail)
        with self.assertRaises(HTTPException) as ctx:
            await self.call(name="no-such-daemon")
        self.assertEqual(ctx.exception.status_code, 404)

    async def test_a_run_whose_record_is_gone_still_answers_with_its_row(self):
        from core.record import layout
        await self.run_row("pruned", "failed", 1, termination_reason="ScriptFailed", error_message="boom")
        shutil.rmtree(layout.daemon_run_folder(self.user, self.row.id, "pruned"), ignore_errors=True)
        d = await self.call("failed")
        self.assertEqual((d.execution_id, d.error_message, d.record_available, d.steps), ("pruned", "boom", False, []))

    async def test_one_user_cannot_read_anothers_daemon_runs(self):
        await self.run_row("mine", "completed", 1)
        other = await _make_user()
        _cleanup(self, other)
        with self.assertRaises(HTTPException) as ctx:
            await self.call(auth={"user_id": other})
        self.assertEqual(ctx.exception.status_code, 404)
        await self.reg.upsert(other, {"name": "nightly", "description": "theirs", "trigger_message": "t", "system_prompt": "s", "tools": []})
        with self.assertRaises(HTTPException):                              # their own daemon of the same name has no runs
            await self.call(auth={"user_id": other})
        await self.reg.delete(other, "nightly")

    async def test_the_outcome_must_be_one_of_the_four(self):
        from api.daemons import get_last_daemon_run
        import typing
        hints = typing.get_type_hints(get_last_daemon_run)
        self.assertEqual(set(typing.get_args(hints["outcome"])), {"any", "completed", "failed", "cancelled"})

    async def test_the_route_exists(self):
        from api.daemons import router
        paths = {(r.path, tuple(sorted(r.methods))) for r in router.routes}
        self.assertIn(("/daemons/{name}/runs/last", ("GET",)), paths)


class TestRealRunsReadBack(unittest.IsolatedAsyncioTestCase):
    """run_daemon for real (script mode, and a cancel), then the endpoint."""

    async def asyncSetUp(self):
        from core.daemons.registry import daemon_registry
        from core.daemons.scripts import script_registry
        self.reg, self.scripts = daemon_registry, script_registry
        self.user = await _make_user()
        _cleanup(self, self.user)

    async def _run(self, row, *, token_flip_after=None):
        from core.daemons.runner import run_daemon
        from core.db.repository import ExecutionMetricsRepo as RealRepo
        import core.execution.worker as worker_mod
        from core.execution import execution_registry
        with patch("config.settings.get_user_session", return_value={}), \
             patch("core.blackboard.ExecutionBlackboard"), \
             patch("core.events_publisher.publish_user_event", new=AsyncMock()), \
             patch.object(worker_mod, "_CANCEL_WATCH_POLL_SECONDS", 0.05):
            task = asyncio.ensure_future(run_daemon(daemon=row, execution_id=_uid("exec")))
            if token_flip_after:
                await asyncio.sleep(token_flip_after)
                await execution_registry.cancel_latest(row.id)
            return await asyncio.wait_for(task, timeout=60)

    async def test_a_script_run_reads_back_with_its_output_and_a_failed_one_with_its_error(self):
        from api.daemons import get_last_daemon_run
        await self.scripts.save(self.user, "ok.py", "print('free space: 120 GB')\n")
        await self.scripts.save(self.user, "bad.py", "import sys\nprint('hub unreachable', file=sys.stderr)\nsys.exit(2)\n")
        ok = await self.reg.upsert(self.user, {"name": "report", "execution_mode": "script", "script_name": "ok.py"})
        bad = await self.reg.upsert(self.user, {"name": "broken", "execution_mode": "script", "script_name": "bad.py"})
        auth = {"user_id": self.user}
        r1 = await self._run(ok)
        r2 = await self._run(bad)
        self.assertTrue(r1["success"])
        self.assertFalse(r2["success"])
        d = await get_last_daemon_run("report", auth=auth)
        self.assertEqual((d.status, d.execution_mode, d.record_available), ("completed", "script", True))
        notes = [s["text"] for s in d.steps if s["type"] == "note"]
        self.assertTrue(any("free space: 120 GB" in n and "exit code 0" in n for n in notes), notes)
        self.assertEqual(d.steps[0]["type"], "trigger")
        self.assertTrue(d.steps[0]["text"].startswith("Run the daemon's saved script"), d.steps[0]["text"])      # not "check your inbox"
        f = await get_last_daemon_run("broken", outcome="failed", auth=auth)
        self.assertEqual((f.status, f.termination_reason), ("failed", "ScriptFailed"))
        self.assertIn("hub unreachable", f.error_message)
        self.assertTrue(any("hub unreachable" in s.get("text", "") and "exit code 2" in s.get("text", "") for s in f.steps if s["type"] == "note"))
        await self.reg.delete(self.user, "report")
        await self.reg.delete(self.user, "broken")

    async def test_a_cancelled_script_run_reads_back_as_cancelled(self):
        from api.daemons import get_last_daemon_run
        await self.scripts.save(self.user, "slow.py", "import time\nprint('started', flush=True)\ntime.sleep(60)\n")
        d = await self.reg.upsert(self.user, {"name": "slowpoke", "execution_mode": "script", "script_name": "slow.py"})
        res = await self._run(d, token_flip_after=2.5)
        self.assertTrue(res["cancelled"])
        got = await get_last_daemon_run("slowpoke", outcome="cancelled", auth={"user_id": self.user})
        self.assertEqual((got.status, got.error_message), ("cancelled", "Cancelled by the user."))
        await self.reg.delete(self.user, "slowpoke")


class TestTrimAfterEveryRun(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await _make_user()
        _cleanup(self, self.user)

    def make_run(self, daemon_id, run_id, age_days, unhappy=False):
        from core.record import layout
        folder = layout.daemon_run_folder(self.user, daemon_id, run_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "0001.jsonl").write_text('{"kind":"user"}\n' + ('{"kind":"error"}\n' if unhappy else ""), encoding="utf-8")
        stamp = time.time() - age_days * 86400
        os.utime(folder, (stamp, stamp))
        return folder

    def runs(self, daemon_id):
        from core.record import layout
        return {p.name for p in layout.daemon_run_folder(self.user, daemon_id, "x").parent.iterdir() if p.is_dir()}

    async def test_only_the_newest_fifty_stay_and_a_recent_failed_run_is_kept(self):
        from core.record.retention import prune_one_daemon
        d = _uid("d")
        for i in range(60):
            self.make_run(d, f"ok-{i:02d}", age_days=0.001 * (60 - i))          # ok-59 is the newest
        old_failed = self.make_run(d, "failed-old", age_days=10, unhappy=True)
        very_old_failed = self.make_run(d, "failed-ancient", age_days=45, unhappy=True)
        removed = prune_one_daemon(self.user, d)
        left = self.runs(d)
        self.assertIn("ok-59", left)
        self.assertIn("failed-old", left)                                      # failed, younger than 30 days: protected
        self.assertNotIn("failed-ancient", left)                               # failed but older than 30 days: goes
        self.assertTrue(old_failed.exists())
        self.assertFalse(very_old_failed.exists())
        self.assertGreater(removed, 0)
        self.assertLessEqual(len([n for n in left if n.startswith("ok-")]), 50)
        self.assertEqual(prune_one_daemon(self.user, d), 0)                    # nothing more to do the second time

    async def test_one_daemons_trim_never_touches_another(self):
        from core.record.retention import prune_one_daemon
        a, b = _uid("d"), _uid("d")
        for i in range(55):
            self.make_run(a, f"a-{i:02d}", 0.001 * (55 - i))
        for i in range(55):
            self.make_run(b, f"b-{i:02d}", 0.001 * (55 - i))
        prune_one_daemon(self.user, a)
        self.assertEqual(len(self.runs(a)), 50)
        self.assertEqual(len(self.runs(b)), 55)

    async def test_a_daemon_with_no_runs_folder_is_a_no_op(self):
        from core.record.retention import prune_one_daemon
        self.assertEqual(prune_one_daemon(self.user, _uid("nothing")), 0)

    async def test_run_daemon_trims_after_each_run(self):
        from core.daemons.runner import run_daemon
        from core.daemons.scripts import script_registry
        await script_registry.save(self.user, "j.py", "print('x')\n")
        daemon = MagicMock()
        daemon.id, daemon.user_id, daemon.name = _uid("daemon"), self.user, "ticker"
        daemon.description, daemon.model, daemon.provider = "d", None, None
        daemon.trigger_message, daemon.system_prompt, daemon.project_id = "t", None, None
        daemon.tools, daemon.max_steps, daemon.kind = [], 5, "standard"
        daemon.execution_mode, daemon.script_name = "script", "j.py"
        for i in range(55):
            self.make_run(daemon.id, f"old-{i:02d}", age_days=1 + 0.001 * (55 - i))
        with patch("core.db.session.AsyncSessionLocal") as sess, patch("core.db.repository.ExecutionMetricsRepo") as repo, \
             patch("core.blackboard.ExecutionBlackboard"), patch("config.settings.get_user_session", return_value={}), \
             patch("core.events_publisher.publish_user_event", new=AsyncMock()):
            sess.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            sess.return_value.__aexit__ = AsyncMock(return_value=False)
            repo.upsert = AsyncMock()
            repo.purge_old_daemon_runs = AsyncMock()
            result = await run_daemon(daemon=daemon, execution_id="the-new-run")
        self.assertTrue(result["success"], result["error"])
        left = self.runs(daemon.id)
        self.assertEqual(len(left), 50)
        self.assertIn("the-new-run", left)                                     # the run that just ended is never the one trimmed


if __name__ == "__main__":
    unittest.main()
