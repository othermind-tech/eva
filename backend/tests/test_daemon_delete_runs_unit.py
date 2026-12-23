"""
Deleting a daemon removes the record of its runs (found by the P-21 survey: the config went, its run folders stayed on disk).

  1. the real registry delete takes the daemon's run folder with it, and only that daemon's
  2. a daemon with no runs, or whose folder was never made, deletes cleanly
  3. a failure to remove the folder never undoes the delete and is logged
  4. the layout function is scoped to one daemon of one user
"""
from __future__ import annotations

import asyncio
import shutil
import unittest
import uuid
from unittest.mock import patch

from core.daemons.registry import daemon_registry
from core.db.models import DaemonConfig, User
from core.db.session import AsyncSessionLocal
from core.record import layout


async def _user():
    u = f"u-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add(User(id=u, email=f"{u}@test.local", username=u, password_hash="x"))
        await db.commit()
    return u


async def _daemon(user, name):
    async with AsyncSessionLocal() as db:
        d = DaemonConfig(user_id=user, name=name, description="d", trigger_message="t", system_prompt="s", tools=[], max_steps=3)
        db.add(d)
        await db.commit()
        await db.refresh(d)
        return d.id


def _runs(user, daemon_id, n=2):
    folders = []
    for i in range(n):
        f = layout.daemon_run_folder(user, daemon_id, f"run{i}")
        f.mkdir(parents=True, exist_ok=True)
        (f / "segment-0001.jsonl").write_text('{"kind":"user"}\n', encoding="utf-8")
        folders.append(f)
    return folders


class TestDeleteDaemonRuns(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await _user()
        self.addCleanup(shutil.rmtree, layout.root() / self.user, True)

    async def test_deleting_a_daemon_removes_its_run_folder(self):
        did = await _daemon(self.user, "gone")
        folders = _runs(self.user, did)
        self.assertTrue(all(f.exists() for f in folders))
        self.assertTrue(await daemon_registry.delete(self.user, "gone"))
        self.assertFalse(any(f.exists() for f in folders))
        self.assertFalse((layout.root() / self.user / "daemons" / layout.safe_name(did)).exists())

    async def test_another_daemons_runs_are_not_touched(self):
        gone, stays = await _daemon(self.user, "gone"), await _daemon(self.user, "stays")
        _runs(self.user, gone)
        kept = _runs(self.user, stays, 3)
        await daemon_registry.delete(self.user, "gone")
        self.assertTrue(all(f.exists() for f in kept))

    async def test_another_users_daemon_of_the_same_name_is_not_touched(self):
        other = await _user()
        self.addCleanup(shutil.rmtree, layout.root() / other, True)
        mine, theirs = await _daemon(self.user, "same"), await _daemon(other, "same")
        _runs(self.user, mine)
        kept = _runs(other, theirs)
        await daemon_registry.delete(self.user, "same")
        self.assertTrue(all(f.exists() for f in kept))

    async def test_a_daemon_that_never_ran_deletes_cleanly(self):
        await _daemon(self.user, "fresh")
        self.assertTrue(await daemon_registry.delete(self.user, "fresh"))

    async def test_deleting_a_daemon_that_does_not_exist_says_so_and_touches_nothing(self):
        did = await _daemon(self.user, "real")
        kept = _runs(self.user, did)
        self.assertFalse(await daemon_registry.delete(self.user, "no-such"))
        self.assertTrue(all(f.exists() for f in kept))

    async def test_a_failure_to_remove_the_folder_does_not_undo_the_delete_and_is_logged(self):
        await _daemon(self.user, "locked")
        with patch.object(layout, "delete_daemon_runs", side_effect=OSError("locked by another process")):
            with self.assertLogs("core.daemons.registry", "WARNING") as cm:
                self.assertTrue(await daemon_registry.delete(self.user, "locked"))
        self.assertTrue(any("could not be removed" in m for m in cm.output))
        self.assertIsNone(await daemon_registry.get(self.user, "locked"))

    async def test_a_folder_that_survives_is_reported(self):
        await _daemon(self.user, "stuck")
        with patch.object(layout, "delete_daemon_runs", return_value=False):
            with self.assertLogs("core.daemons.registry", "WARNING") as cm:
                self.assertTrue(await daemon_registry.delete(self.user, "stuck"))
        self.assertTrue(any("could not be fully removed" in m for m in cm.output))


class TestLayoutFunction(unittest.TestCase):

    def test_it_removes_one_daemon_of_one_user_only(self):
        u1, u2 = f"u-{uuid.uuid4().hex[:6]}", f"u-{uuid.uuid4().hex[:6]}"
        for u in (u1, u2):
            self.addCleanup(shutil.rmtree, layout.root() / u, True)
        a, b, c = _runs(u1, "d1"), _runs(u1, "d2"), _runs(u2, "d1")
        self.assertTrue(layout.delete_daemon_runs(u1, "d1"))
        self.assertFalse(any(f.exists() for f in a))
        self.assertTrue(all(f.exists() for f in b + c))

    def test_a_missing_folder_counts_as_gone(self):
        self.assertTrue(layout.delete_daemon_runs(f"u-{uuid.uuid4().hex[:6]}", "never"))

    def test_an_unsafe_id_cannot_reach_outside_the_daemons_folder(self):
        u = f"u-{uuid.uuid4().hex[:6]}"
        self.addCleanup(shutil.rmtree, layout.root() / u, True)
        keep = layout.root() / u / "conversations" / "c1"
        keep.mkdir(parents=True)
        layout.delete_daemon_runs(u, "../conversations/c1")
        self.assertTrue(keep.exists())


if __name__ == "__main__":
    unittest.main()
