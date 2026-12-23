"""
A daemon run loads the user's saved settings (2026-12-06).

A request or a chat run loaded them; a daemon run did not. After a restart with nobody signed in, it read a blank session:
approval mode "auto" whatever the user chose, no protected paths, no hooks, and no model for a daemon without its own.
"""
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from config.settings import _USER_SESSIONS, get_user_session
from core.auth.hydration import ensure_user_session
from core.daemons import runner
from core.daemons.registry import daemon_registry
from core.db.models import User, UserPreference
from core.db.session import AsyncSessionLocal


def _uid():
    return f"ds-{uuid.uuid4().hex[:8]}"


class Base(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = _uid()
        async with AsyncSessionLocal() as db:
            db.add(User(id=self.user, email=f"{self.user}@t.local", username=self.user, password_hash="x"))
            db.add(UserPreference(user_id=self.user, provider="saved-provider", model="saved-model", tools=[],
                                  tool_approval_mode="always_ask", protected_paths=["*.secret"],
                                  tool_hooks=[{"event": "PreToolUse", "name": "h"}]))
            await db.commit()
        _USER_SESSIONS.pop(self.user, None)
        self.addCleanup(_USER_SESSIONS.pop, self.user, None)


class TestEnsureUserSession(Base):

    async def test_a_session_nobody_loaded_is_the_blank_one(self):
        # the starting point of the bug: this is what a daemon run read after a restart
        blank = get_user_session(self.user)
        self.assertEqual((blank["provider"], blank["tool_approval_mode"], blank["protected_paths"]), ("", "auto", []))

    async def test_it_loads_what_the_user_saved(self):
        self.assertTrue(await ensure_user_session(self.user))
        session = get_user_session(self.user)
        self.assertEqual((session["provider"], session["model"]), ("saved-provider", "saved-model"))
        self.assertEqual(session["tool_approval_mode"], "always_ask")
        self.assertEqual(session["protected_paths"], ["*.secret"])
        self.assertEqual(session["tool_hooks"], [{"event": "PreToolUse", "name": "h"}])

    async def test_a_session_that_is_loaded_is_left_alone(self):
        _USER_SESSIONS[self.user] = {"provider": "p", "model": "m", "tool_approval_mode": "auto", "api_key": "k"}
        self.assertFalse(await ensure_user_session(self.user))
        self.assertEqual(get_user_session(self.user)["tool_approval_mode"], "auto")         # not replaced by the database's
        self.assertEqual(get_user_session(self.user)["api_key"], "k")

    async def test_a_user_with_nothing_saved_gets_the_defaults_and_no_error(self):
        nobody = _uid()
        self.addCleanup(_USER_SESSIONS.pop, nobody, None)
        self.assertTrue(await ensure_user_session(nobody))
        self.assertIn("tool_approval_mode", get_user_session(nobody))

    async def test_a_database_that_cannot_be_read_does_not_stop_the_run_and_says_so(self):
        with patch("core.db.session.AsyncSessionLocal", side_effect=RuntimeError("db down")), \
                self.assertLogs("core.auth.hydration", level="WARNING") as logs:
            self.assertFalse(await ensure_user_session(self.user))
        self.assertIn("db down", logs.output[0])


class TestTheRunLoadsThem(Base):
    """Through the real run_daemon: what it hands to the provider check is what the user saved."""

    async def test_a_daemon_without_its_own_model_runs_on_the_saved_one(self):
        name = _uid()
        await daemon_registry.upsert(self.user, {"name": name, "run_interval_seconds": 3600})
        daemon = await daemon_registry.get(self.user, name)
        seen = []

        def plan_run(provider, model, fallbacks):
            seen.append((provider, model, get_user_session(self.user)["tool_approval_mode"]))
            return SimpleNamespace(ok=False, failure_message=lambda: "stop here", primary_problem=None, promoted=False)

        self.assertEqual(get_user_session(self.user)["provider"], "")
        with patch("core.providers.usability.plan_run", new=plan_run):
            result = await runner.run_daemon(daemon=daemon, execution_id=str(uuid.uuid4()))
        self.assertEqual(seen, [("saved-provider", "saved-model", "always_ask")])
        self.assertFalse(result["success"])


if __name__ == "__main__":
    unittest.main()
