"""
P-05c: an event-triggered daemon reacts only to its own user's executions.

Before: list_subscribed() filtered by project but not by user. On a system with more than one user, a daemon with no project that
subscribed to execution.completed / execution.failed fired on ANY user's execution, and the trigger message it received carried a
stranger's execution id and duration. Inert with one user per install; this closes it before EVA is hosted for several.

What these pin:
  1. the events carry user_id and every place that publishes them fills it in
  2. list_subscribed matches only the daemons of the event's user, global daemons included, and nobody when the user is unknown
  3. the event handler in main.py hands the event's user to it
  4. what already worked still does (the project rules, disabled daemons, other event types)
"""
from __future__ import annotations

import ast
import pathlib
import unittest
import uuid

from core.db.models import User
from core.db.session import AsyncSessionLocal

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _uid(prefix="u"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class TestEventsCarryTheUser(unittest.TestCase):

    def test_both_events_have_a_user_id_that_defaults_to_unknown(self):
        from core.events import ExecutionCompleted, ExecutionFailed
        c = ExecutionCompleted(execution_id="e", duration_ms=1)
        f = ExecutionFailed(execution_id="e", duration_ms=1, error_type="X")
        self.assertIsNone(c.user_id)
        self.assertIsNone(f.user_id)
        self.assertEqual(ExecutionCompleted(execution_id="e", duration_ms=1, user_id="u1").user_id, "u1")
        self.assertEqual(ExecutionFailed(execution_id="e", duration_ms=1, error_type="X", user_id="u2").user_id, "u2")

    def test_every_place_that_publishes_them_sets_the_user(self):
        seen = 0
        for rel in ("core/execution/runner.py", "core/execution/pev_runner.py"):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("ExecutionCompleted", "ExecutionFailed"):
                    seen += 1
                    kws = {k.arg: ast.unparse(k.value) for k in node.keywords}
                    with self.subTest(file=rel, line=node.lineno):
                        self.assertEqual(kws.get("user_id"), "execution.user_id")
                        self.assertEqual(kws.get("project_id"), "execution.parent_project_id")      # the project rule is untouched
        self.assertEqual(seen, 6)                                      # 3 sites in each runner: a new site must be added here

    def test_no_other_code_builds_these_events_without_a_user(self):
        for path in list((ROOT / "core").rglob("*.py")) + list((ROOT / "api").rglob("*.py")) + list((ROOT / "tools").rglob("*.py")):
            if path.name in ("runner.py", "pev_runner.py", "events.py"):
                continue
            src = path.read_text(encoding="utf-8")
            self.assertNotIn("ExecutionCompleted(", src, path.name)
            self.assertNotIn("ExecutionFailed(", src, path.name)

    def test_the_event_handler_hands_the_events_user_to_the_lookup(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('_user_id = getattr(event, "user_id", None)', src)
        self.assertIn("_trigger_subscribed_daemons(evt_type, _data, _project_id, _user_id)", src)
        self.assertIn("list_subscribed(event_type, project_id=project_id, user_id=user_id)", src)


class TestListSubscribedUserScoping(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.daemons.registry import daemon_registry
        self.reg = daemon_registry
        self.a, self.b = _uid("scope-a"), _uid("scope-b")
        async with AsyncSessionLocal() as db:
            for u in (self.a, self.b):
                db.add(User(id=u, email=f"{u}@test.local", username=u, password_hash="x"))
            await db.commit()
        self.made = []

    async def asyncTearDown(self):
        for user, name in self.made:
            await self.reg.delete(user, name)

    async def make(self, user, name, project_id=None, enabled=True, events=("execution.completed",)):
        await self.reg.upsert(user, {"name": name, "event_subscriptions": list(events), "enabled": enabled, "project_id": project_id})
        self.made.append((user, name))

    async def names(self, event, *, user, project_id=None):
        return sorted(d.name for d in await self.reg.list_subscribed(event, project_id=project_id, user_id=user))

    async def test_a_global_daemon_reacts_only_to_its_own_users_executions(self):
        await self.make(self.a, "a-global")
        await self.make(self.b, "b-global")
        self.assertEqual(await self.names("execution.completed", user=self.a), ["a-global"])
        self.assertEqual(await self.names("execution.completed", user=self.b), ["b-global"])

    async def test_the_same_daemon_name_in_two_accounts_never_crosses(self):
        await self.make(self.a, "watcher")
        await self.make(self.b, "watcher")
        got = await self.reg.list_subscribed("execution.completed", user_id=self.a)
        self.assertEqual([(d.user_id, d.name) for d in got], [(self.a, "watcher")])

    async def test_a_project_daemon_needs_both_its_user_and_its_project(self):
        await self.make(self.a, "a-proj", project_id="proj-1")
        self.assertEqual(await self.names("execution.completed", user=self.a, project_id="proj-1"), ["a-proj"])
        self.assertEqual(await self.names("execution.completed", user=self.b, project_id="proj-1"), [])       # right project, wrong user
        self.assertEqual(await self.names("execution.completed", user=self.a, project_id="proj-2"), [])       # right user, wrong project
        self.assertEqual(await self.names("execution.completed", user=self.a, project_id=None), [])

    async def test_an_event_without_a_user_matches_nobody(self):
        await self.make(self.a, "a-global")
        for unknown in (None, ""):
            with self.subTest(user=unknown):
                with self.assertLogs("core.daemons.registry", level="WARNING") as logs:
                    got = await self.reg.list_subscribed("execution.completed", user_id=unknown)
                self.assertEqual(got, [])
                self.assertTrue(any("no user_id" in line for line in logs.output))
        self.assertEqual(await self.reg.list_subscribed("execution.completed"), [])          # the old call shape: fail closed

    async def test_the_rules_that_already_worked_still_work_per_user(self):
        await self.make(self.a, "a-off", enabled=False)
        await self.make(self.a, "a-failed-only", events=("execution.failed",))
        await self.make(self.a, "a-on")
        self.assertEqual(await self.names("execution.completed", user=self.a), ["a-on"])          # disabled and other event types stay out
        self.assertEqual(await self.names("execution.failed", user=self.a), ["a-failed-only"])


if __name__ == "__main__":
    unittest.main()
