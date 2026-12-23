"""
POST /daemons/{name}/trigger takes an optional `context_message` (api/daemons.py): the monitor's "Add context for this trigger" box.

Found when the frontend noted the box is offered for a script daemon, which ignores it: the endpoint took no body at all, so the box did
nothing for ANY daemon. Now:
  - a model daemon gets the context added to its configured task for that one run (not saved, not replacing the task)
  - a script daemon refuses it (422, nothing started) instead of silently ignoring it
  - a blank context counts as none; no body and `{}` work as before; the response says whether the context was used
"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api import daemons as api_daemons
from core.auth.dependencies import get_current_auth
from core.daemons.runner import _DEFAULT_TRIGGER


def daemon(trigger="Check the build and report.", mode="agent", **kw):
    base = dict(name="d", user_id="u", enabled=True, project_id=None, lifecycle_status="idle", trigger_message=trigger, execution_mode=mode)
    base.update(kw)
    return SimpleNamespace(**base)


def registry(d):
    reg = MagicMock()
    reg.get = AsyncMock(return_value=d)
    reg.set_lifecycle_status = AsyncMock()
    reg.record_outcome = AsyncMock()
    return reg


async def settle():
    for _ in range(30):
        await asyncio.sleep(0)


class TestTheEndpoint(unittest.IsolatedAsyncioTestCase):

    async def trigger(self, d, body=None):
        reg = registry(d)
        run = AsyncMock(return_value={"success": True})
        with patch.object(api_daemons, "daemon_registry", reg), patch("core.daemons.runner.run_daemon", new=run):
            result = await api_daemons.trigger_daemon("d", body, auth={"user_id": "u"})
            await settle()
        self.reg, self.run = reg, run
        return result

    async def test_no_body_is_a_plain_trigger_as_before(self):
        r = await self.trigger(daemon())
        self.assertEqual((r.triggered, r.context_used), (True, False))
        self.assertIsNone(self.run.await_args.kwargs["override_trigger"])

    async def test_the_project_sync_style_call_without_a_body_still_works(self):
        reg = registry(daemon())
        with patch.object(api_daemons, "daemon_registry", reg), patch("core.daemons.runner.run_daemon", new=AsyncMock(return_value={})) as run:
            r = await api_daemons.trigger_daemon(name="d", auth={"user_id": "u"})        # how api/projects.py calls it
            await settle()
        self.assertTrue(r.triggered)
        self.assertIsNone(run.await_args.kwargs["override_trigger"])

    async def test_context_is_added_to_the_configured_task_not_replacing_it(self):
        r = await self.trigger(daemon(), api_daemons.DaemonTriggerRequest(context_message="  Focus on the flaky test.  "))
        self.assertTrue(r.context_used)
        text = self.run.await_args.kwargs["override_trigger"]
        self.assertTrue(text.startswith("Check the build and report."))
        self.assertIn("Additional context for this run, from the user:\nFocus on the flaky test.", text)

    async def test_a_daemon_with_no_configured_task_uses_the_default_one_plus_the_context(self):
        await self.trigger(daemon(trigger=None), api_daemons.DaemonTriggerRequest(context_message="note"))
        self.assertTrue(self.run.await_args.kwargs["override_trigger"].startswith(_DEFAULT_TRIGGER))

    async def test_a_blank_context_counts_as_none(self):
        for blank in ("", "   ", "\n\t "):
            with self.subTest(repr(blank)):
                r = await self.trigger(daemon(), api_daemons.DaemonTriggerRequest(context_message=blank))
                self.assertFalse(r.context_used)
                self.assertIsNone(self.run.await_args.kwargs["override_trigger"])

    async def test_the_context_is_not_saved_on_the_daemon(self):
        d = daemon()
        await self.trigger(d, api_daemons.DaemonTriggerRequest(context_message="only this once"))
        self.assertEqual(d.trigger_message, "Check the build and report.")
        self.reg.upsert.assert_not_called()                                  # nothing is written back to the daemon

    async def test_a_script_daemon_refuses_context_and_starts_nothing(self):
        reg = registry(daemon(mode="script", trigger=None))
        with patch.object(api_daemons, "daemon_registry", reg), patch("core.daemons.runner.run_daemon", new=AsyncMock()) as run:
            with self.assertRaises(HTTPException) as caught:
                await api_daemons.trigger_daemon("d", api_daemons.DaemonTriggerRequest(context_message="more info"), auth={"user_id": "u"})
            await settle()
        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("saved script", caught.exception.detail)
        reg.set_lifecycle_status.assert_not_awaited()
        run.assert_not_awaited()

    async def test_a_script_daemon_without_context_runs_as_before(self):
        r = await self.trigger(daemon(mode="script", trigger=None), api_daemons.DaemonTriggerRequest(context_message="  "))
        self.assertEqual((r.triggered, r.context_used), (True, False))
        self.assertIsNone(self.run.await_args.kwargs["override_trigger"])

    async def test_the_other_guards_still_come_first(self):
        with self.assertRaises(HTTPException) as caught:
            await self.trigger(daemon(enabled=False), api_daemons.DaemonTriggerRequest(context_message="x"))
        self.assertEqual(caught.exception.status_code, 403)


class TestOverHttp(unittest.TestCase):
    """The real FastAPI route: an optional body, the length limit, the 422 for a script daemon."""

    def call(self, d, **post):
        app = FastAPI()
        app.include_router(api_daemons.router)
        app.dependency_overrides[get_current_auth] = lambda: {"user_id": "u", "session_id": "s"}
        run = AsyncMock(return_value={"success": True})
        with patch.object(api_daemons, "daemon_registry", registry(d)), patch("core.daemons.runner.run_daemon", new=run):
            with TestClient(app) as client:
                resp = client.post("/daemons/d/trigger", **post)
        return resp, run

    def test_no_body(self):
        resp, run = self.call(daemon())
        self.assertEqual((resp.status_code, resp.json()["context_used"]), (200, False))

    def test_an_empty_object(self):
        resp, run = self.call(daemon(), json={})
        self.assertEqual((resp.status_code, resp.json()["context_used"]), (200, False))

    def test_with_context(self):
        resp, run = self.call(daemon(), json={"context_message": "look at module x"})
        self.assertEqual((resp.status_code, resp.json()["context_used"]), (200, True))

    def test_too_long_a_context_is_refused(self):
        resp, run = self.call(daemon(), json={"context_message": "x" * 4001})
        self.assertEqual(resp.status_code, 422)
        run.assert_not_awaited()
        self.assertEqual(self.call(daemon(), json={"context_message": "x" * 4000})[0].status_code, 200)

    def test_a_script_daemon_with_context_is_a_422_with_a_reason(self):
        resp, run = self.call(daemon(mode="script", trigger=None), json={"context_message": "more"})
        self.assertEqual(resp.status_code, 422)
        self.assertIn("saved script", resp.json().get("detail", str(resp.json())))
        run.assert_not_awaited()

    def test_the_model_of_the_request_has_the_limit(self):
        with self.assertRaises(ValidationError):
            api_daemons.DaemonTriggerRequest(context_message="x" * 4001)


if __name__ == "__main__":
    unittest.main()
