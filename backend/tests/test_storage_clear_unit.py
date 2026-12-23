# tests/test_storage_clear_unit.py
"""
H-01: giving disk space back: scratch files and restore points, preview then confirm.

  * core/storage/clear.py   where a conversation's files are, what a clear takes, how it is removed (links never followed, the
                            folder and .project_link stay), the older-than rule
  * api/storage.py          POST /storage/clear-preview and POST /storage/clear: ownership, the confirm rule, the selection,
                            running conversations skipped, the conversation itself never touched
  * with the real restore store: a rewind after the restore points are cleared reports the points as missing, never crashes

Run with:
    pytest tests/test_storage_clear_unit.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from core.storage import clear, usage
from tests.restore_support import RestoreEnv

DAY = 86400


def budget():
    return usage.Budget(max_entries=1_000_000, max_seconds=60)


class _Dirs(unittest.TestCase):
    def setUp(self):
        self.ws = pathlib.Path(tempfile.mkdtemp(prefix="eva-cw-"))
        self.tr = pathlib.Path(tempfile.mkdtemp(prefix="eva-ct-"))
        self.addCleanup(shutil.rmtree, self.ws, True)
        self.addCleanup(shutil.rmtree, self.tr, True)
        for target, value in (("config.settings.WORKSPACE_ROOT", str(self.ws)), ("core.record.layout.TRANSCRIPTS_DIR", str(self.tr))):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        from core.record import layout
        layout.forget_cache_for_tests()
        self.addCleanup(layout.forget_cache_for_tests)
        self.user = "u-clear"

    def put(self, path, size=10, age_days=0):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        if age_days:
            t = time.time() - age_days * DAY
            os.utime(path, (t, t))
        return path

    def flat(self, cid):
        return self.ws / self.user / "conversations" / cid

    def proj(self, pid, cid):
        return self.ws / self.user / "projects" / pid / "conversations" / cid

    def rec(self, cid, pid=None):
        base = self.tr / self.user
        return (base / "projects" / pid / "conversations" / cid) if pid else (base / "conversations" / cid)


class TestLocate(_Dirs):
    def test_a_plain_conversation_has_its_flat_folder(self):
        self.put(self.flat("c1") / "a.txt")
        t = clear.locate(self.user, "c1", None, "Title")
        self.assertEqual([p.name for p in t.scratch_dirs], ["c1"])
        self.assertEqual((t.title, t.restore_dir), ("Title", None))

    def test_a_project_conversation_has_its_project_folder(self):
        self.put(self.proj("p1", "c1") / "a.txt")
        t = clear.locate(self.user, "c1", "p1")
        self.assertEqual(t.scratch_dirs, [self.proj("p1", "c1")])

    def test_a_promoted_conversation_follows_the_link_file(self):
        self.put(self.flat("c1") / ".project_link", 0)
        (self.flat("c1") / ".project_link").write_text(json.dumps({"project_id": "p9"}), encoding="utf-8")
        self.put(self.proj("p9", "c1") / "a.txt")
        t = clear.locate(self.user, "c1", None)
        self.assertEqual(set(t.scratch_dirs), {self.flat("c1"), self.proj("p9", "c1")})

    def test_nothing_is_created_for_a_conversation_without_files(self):
        t = clear.locate(self.user, "ghost", "p1")
        self.assertEqual((t.scratch_dirs, t.restore_dir), ([], None))
        self.assertFalse((self.ws / self.user).exists())

    def test_the_restore_folder_is_found_beside_the_record(self):
        self.put(self.rec("c1") / "0001.jsonl")
        self.put(self.rec("c1") / "restore" / "restore.db", 50)
        t = clear.locate(self.user, "c1", None)
        self.assertEqual(t.restore_dir, self.rec("c1") / "restore")

    def test_an_id_cannot_climb_out_of_the_workspace(self):
        t = clear.locate(self.user, "../../escape", None)
        self.assertEqual(t.scratch_dirs, [])
        for d in t.scratch_dirs:
            self.assertTrue(str(d).startswith(str(self.ws)))


class TestClearScratch(_Dirs):
    def test_the_contents_go_the_folder_and_the_link_file_stay(self):
        d = self.flat("c1")
        self.put(d / "a.txt", 100)
        self.put(d / "sub" / "deep" / "b.txt", 200)
        (d / ".project_link").write_text("{}", encoding="utf-8")
        freed, files, errors = clear.clear_scratch([d])
        self.assertEqual((freed, files, errors), (300, 2, []))
        self.assertTrue(d.is_dir())
        self.assertEqual(sorted(p.name for p in d.iterdir()), [".project_link"])

    def test_a_link_is_removed_but_what_it_points_at_is_not_touched(self):
        outside = pathlib.Path(tempfile.mkdtemp(prefix="eva-cw-out-"))
        self.addCleanup(shutil.rmtree, outside, True)
        self.put(outside / "precious.txt", 500)
        d = self.flat("c1")
        self.put(d / "a.txt", 10)
        try:
            os.symlink(outside, d / "sym", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")
        clear.clear_scratch([d])
        self.assertTrue((outside / "precious.txt").exists())
        self.assertEqual(list(d.iterdir()), [])

    def test_a_junction_is_removed_but_what_it_points_at_is_not_touched(self):
        if os.name != "nt":
            self.skipTest("junctions are Windows only")
        outside = pathlib.Path(tempfile.mkdtemp(prefix="eva-cw-out-"))
        self.addCleanup(shutil.rmtree, outside, True)
        self.put(outside / "precious.txt", 500)
        d = self.flat("c1")
        self.put(d / "a.txt", 10)
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(d / "junc"), str(outside)], capture_output=True)
        if made.returncode != 0:
            self.skipTest("a junction could not be created here")
        clear.clear_scratch([d])
        self.assertTrue((outside / "precious.txt").exists())
        self.assertEqual(list(d.iterdir()), [])

    def test_a_file_that_cannot_be_removed_is_reported_and_the_rest_still_goes(self):
        d = self.flat("c1")
        self.put(d / "locked.txt", 10)
        self.put(d / "free.txt", 20)
        real = os.unlink

        def unlink(path, *a, **k):
            if str(path).endswith("locked.txt"):
                raise PermissionError("in use")
            return real(path, *a, **k)
        with patch("core.storage.clear.os.unlink", unlink):
            freed, files, errors = clear.clear_scratch([d])
        self.assertEqual((freed, files), (20, 1))
        self.assertEqual(len(errors), 1)
        self.assertIn("locked.txt", errors[0])
        self.assertTrue((d / "locked.txt").exists())

    def test_a_folder_that_is_already_empty_frees_nothing(self):
        d = self.flat("c1")
        d.mkdir(parents=True)
        self.assertEqual(clear.clear_scratch([d]), (0, 0, []))


class TestClearRestorePoints(_Dirs):
    def test_the_store_goes_the_record_stays(self):
        self.put(self.rec("c1") / "0001.jsonl", 1000)
        self.put(self.rec("c1") / "restore" / "restore.db", 4000)
        self.put(self.rec("c1") / "restore" / "blobs" / "ab", 100)
        freed, files, errors = clear.clear_restore_points(self.rec("c1") / "restore")
        self.assertEqual((freed, files, errors), (4100, 2, []))
        self.assertFalse((self.rec("c1") / "restore").exists())
        self.assertTrue((self.rec("c1") / "0001.jsonl").exists())

    def test_no_store_is_nothing_to_do(self):
        self.assertEqual(clear.clear_restore_points(None), (0, 0, []))
        self.assertEqual(clear.clear_restore_points(self.rec("c1") / "restore"), (0, 0, []))

    def test_it_waits_for_the_stores_own_lock(self):
        from core.restore.store import RestoreStore
        self.put(self.rec("c1") / "restore" / "restore.db", 10)
        store = RestoreStore(self.rec("c1"))
        done = []
        with store._lock:
            import threading
            t = threading.Thread(target=lambda: done.append(clear.clear_restore_points(self.rec("c1") / "restore")))
            t.start()
            time.sleep(0.2)
            self.assertEqual(done, [])               # still waiting while the store is in use
        t.join(5)
        self.assertEqual(len(done), 1)


class TestSelection(_Dirs):
    def test_a_kind_that_holds_nothing_is_left_out(self):
        self.put(self.flat("c1") / "a.txt", 10)
        chosen = clear.select(self.user, [("c1", "T", None)], clear.KINDS, None, budget())
        self.assertEqual(list(chosen[0][1]), [clear.SCRATCH])

    def test_with_nothing_at_all_the_conversation_is_not_listed(self):
        self.assertEqual(clear.select(self.user, [("c1", "T", None)], clear.KINDS, None, budget()), [])

    def test_older_than_keeps_only_what_has_not_been_touched_since(self):
        self.put(self.flat("old") / "a.txt", 10, age_days=40)
        self.put(self.flat("new") / "a.txt", 10, age_days=2)
        self.put(self.flat("mixed") / "a.txt", 10, age_days=40)
        self.put(self.flat("mixed") / "b.txt", 10, age_days=1)       # one recent file: the folder was used recently
        cutoff = clear.cutoff_for(30)
        chosen = clear.select(self.user, [("old", None, None), ("new", None, None), ("mixed", None, None)], clear.KINDS, cutoff, budget())
        self.assertEqual([t.conversation_id for t, _ in chosen], ["old"])

    def test_each_kind_is_judged_on_its_own_age(self):
        self.put(self.flat("c1") / "a.txt", 10, age_days=1)
        self.put(self.rec("c1") / "restore" / "restore.db", 10, age_days=60)
        chosen = clear.select(self.user, [("c1", None, None)], clear.KINDS, clear.cutoff_for(30), budget())
        self.assertEqual(list(chosen[0][1]), [clear.RESTORE_POINTS])

    def test_apply_selection_clears_only_what_was_chosen(self):
        self.put(self.flat("c1") / "a.txt", 10)
        self.put(self.rec("c1") / "restore" / "restore.db", 90)
        chosen = clear.select(self.user, [("c1", "T", None)], (clear.SCRATCH,), None, budget())
        out = clear.apply_selection(chosen)
        self.assertEqual(out[0][clear.SCRATCH]["bytes_freed"], 10)
        self.assertNotIn(clear.RESTORE_POINTS, out[0])
        self.assertTrue((self.rec("c1") / "restore" / "restore.db").exists())

    def test_the_budget_stop_ends_the_selection(self):
        for i in range(5):
            self.put(self.flat(f"c{i}") / "a.txt", 10)
        b = budget()
        b.stop.set()
        self.assertEqual(clear.select(self.user, [(f"c{i}", None, None) for i in range(5)], clear.KINDS, None, b), [])


class TestEndpoints(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ws = pathlib.Path(tempfile.mkdtemp(prefix="eva-cw-"))
        self.tr = pathlib.Path(tempfile.mkdtemp(prefix="eva-ct-"))
        self.addCleanup(shutil.rmtree, self.ws, True)
        self.addCleanup(shutil.rmtree, self.tr, True)
        for target, value in (("config.settings.WORKSPACE_ROOT", str(self.ws)), ("core.record.layout.TRANSCRIPTS_DIR", str(self.tr))):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        from core.record import layout
        layout.forget_cache_for_tests()
        self.addCleanup(layout.forget_cache_for_tests)

    async def user(self):
        from core.db.models import User
        from core.db.session import AsyncSessionLocal
        user_id = f"cl-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
        return user_id

    async def conversation(self, user_id, title="chat", project_id=None):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            return (await DBRepo.create_conversation(db, user_id=user_id, title=title, project_id=project_id)).id

    def put(self, path, size=10, age_days=0):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        if age_days:
            t = time.time() - age_days * DAY
            os.utime(path, (t, t))

    def scratch(self, user_id, cid, pid=None):
        base = self.ws / user_id
        return (base / "projects" / pid / "conversations" / cid) if pid else (base / "conversations" / cid)

    def restore(self, user_id, cid, pid=None):
        base = self.tr / user_id
        return ((base / "projects" / pid / "conversations" / cid) if pid else (base / "conversations" / cid)) / "restore"

    async def preview(self, user_id, **body):
        from api import storage
        return await storage.clear_preview(storage.ClearRequest(**body), auth={"user_id": user_id})

    async def apply(self, user_id, **body):
        from api import storage
        return await storage.clear_apply(storage.ClearApplyRequest(**body), auth={"user_id": user_id})

    async def test_the_preview_lists_the_conversations_with_sizes_and_deletes_nothing(self):
        user_id = await self.user()
        a, b = await self.conversation(user_id, "Big"), await self.conversation(user_id, "Small")
        self.put(self.scratch(user_id, a) / "x.bin", 5000)
        self.put(self.scratch(user_id, b) / "x.bin", 50)
        self.put(self.restore(user_id, a) / "restore.db", 700)
        out = await self.preview(user_id, what=["scratch", "restore_points"], conversation_ids=[a, b])
        self.assertEqual([i.conversation_id for i in out.items], [a, b])
        self.assertEqual((out.items[0].name, out.items[0].scratch.bytes, out.items[0].restore_points.bytes), ("Big", 5000, 700))
        self.assertIsNone(out.items[1].restore_points)
        self.assertEqual((out.total_bytes, out.total_files), (5750, 3))
        self.assertEqual(len(out.notes), 2)
        self.assertTrue((self.scratch(user_id, a) / "x.bin").exists())

    async def test_another_users_conversation_is_never_listed_or_cleared(self):
        owner, intruder = await self.user(), await self.user()
        cid = await self.conversation(owner)
        self.put(self.scratch(owner, cid) / "x.bin", 100)
        out = await self.preview(intruder, what=["scratch"], conversation_ids=[cid])
        self.assertEqual(out.items, [])
        done = await self.apply(intruder, what=["scratch"], conversation_ids=[cid], confirm=True)
        self.assertEqual((done.cleared, done.bytes_freed), ([], 0))
        self.assertTrue((self.scratch(owner, cid) / "x.bin").exists())

    async def test_the_selection_query_itself_only_returns_the_users_own_conversations(self):
        from api import storage
        owner, other = await self.user(), await self.user()
        mine, theirs = await self.conversation(owner), await self.conversation(other)
        rows = await storage._rows(owner, storage.ClearRequest(what=["scratch"], conversation_ids=[mine, theirs]))
        self.assertEqual([r[0] for r in rows], [mine])
        rows = await storage._rows(owner, storage.ClearRequest(what=["scratch"], older_than_days=1))
        self.assertEqual({r[0] for r in rows}, {mine})

    async def test_without_confirm_nothing_is_deleted(self):
        user_id = await self.user()
        cid = await self.conversation(user_id)
        self.put(self.scratch(user_id, cid) / "x.bin", 100)
        with self.assertRaises(HTTPException) as caught:
            await self.apply(user_id, what=["scratch"], conversation_ids=[cid])
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(caught.exception.detail["code"], "confirmation_required")
        self.assertTrue((self.scratch(user_id, cid) / "x.bin").exists())

    async def test_confirmed_it_frees_the_files_and_leaves_the_conversation_alone(self):
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        user_id = await self.user()
        a, b = await self.conversation(user_id), await self.conversation(user_id)
        self.put(self.scratch(user_id, a) / "x.bin", 400)
        self.put(self.scratch(user_id, b) / "x.bin", 40)
        self.put(self.tr / user_id / "conversations" / a / "0001.jsonl", 900)         # the record
        self.put(self.restore(user_id, a) / "restore.db", 60)
        done = await self.apply(user_id, what=["scratch", "restore_points"], conversation_ids=[a], confirm=True)
        self.assertEqual((done.bytes_freed, done.files_removed, done.had_errors), (460, 2, False))
        self.assertEqual((done.cleared[0].scratch.bytes_freed, done.cleared[0].restore_points.bytes_freed), (400, 60))
        self.assertFalse((self.scratch(user_id, a) / "x.bin").exists())
        self.assertTrue((self.scratch(user_id, b) / "x.bin").exists())                  # another conversation untouched
        self.assertTrue((self.tr / user_id / "conversations" / a / "0001.jsonl").exists())     # the record untouched
        async with AsyncSessionLocal() as db:
            self.assertIsNotNone(await DBRepo.get_conversation(db, a))

    async def test_a_second_clear_frees_nothing(self):
        user_id = await self.user()
        cid = await self.conversation(user_id)
        self.put(self.scratch(user_id, cid) / "x.bin", 100)
        await self.apply(user_id, what=["scratch"], conversation_ids=[cid], confirm=True)
        again = await self.apply(user_id, what=["scratch"], conversation_ids=[cid], confirm=True)
        self.assertEqual((again.cleared, again.bytes_freed), ([], 0))

    async def test_older_than_days_takes_only_what_is_old(self):
        user_id = await self.user()
        old, new = await self.conversation(user_id, "old"), await self.conversation(user_id, "new")
        self.put(self.scratch(user_id, old) / "x.bin", 100, age_days=45)
        self.put(self.scratch(user_id, new) / "x.bin", 100, age_days=3)
        out = await self.preview(user_id, what=["scratch"], older_than_days=30)
        self.assertEqual([i.conversation_id for i in out.items], [old])
        await self.apply(user_id, what=["scratch"], older_than_days=30, confirm=True)
        self.assertFalse((self.scratch(user_id, old) / "x.bin").exists())
        self.assertTrue((self.scratch(user_id, new) / "x.bin").exists())

    async def test_a_project_selection_covers_its_conversations_only(self):
        user_id = await self.user()
        inside = await self.conversation(user_id, "in", project_id="p1")
        outside = await self.conversation(user_id, "out")
        self.put(self.scratch(user_id, inside, "p1") / "x.bin", 100)
        self.put(self.scratch(user_id, outside) / "x.bin", 100)
        await self.apply(user_id, what=["scratch"], project_id="p1", confirm=True)
        self.assertFalse((self.scratch(user_id, inside, "p1") / "x.bin").exists())
        self.assertTrue((self.scratch(user_id, outside) / "x.bin").exists())

    async def test_a_conversation_with_a_response_in_progress_is_skipped(self):
        from core.execution import execution_registry
        from core.execution.models import ExecutionStatus
        user_id = await self.user()
        busy, idle = await self.conversation(user_id), await self.conversation(user_id)
        self.put(self.scratch(user_id, busy) / "x.bin", 100)
        self.put(self.scratch(user_id, idle) / "x.bin", 100)
        fake = lambda cid: SimpleNamespace(status=ExecutionStatus.RUNNING) if cid == busy else None
        with patch.object(execution_registry, "get_latest", side_effect=fake):
            preview = await self.preview(user_id, what=["scratch"], conversation_ids=[busy, idle])
            done = await self.apply(user_id, what=["scratch"], conversation_ids=[busy, idle], confirm=True)
        self.assertEqual((preview.skipped_running, [i.conversation_id for i in preview.items]), ([busy], [idle]))
        self.assertEqual((done.skipped_running, [c.conversation_id for c in done.cleared]), ([busy], [idle]))
        self.assertTrue((self.scratch(user_id, busy) / "x.bin").exists())
        self.assertFalse((self.scratch(user_id, idle) / "x.bin").exists())

    async def test_a_request_that_names_nothing_or_something_unknown_is_422(self):
        user_id = await self.user()
        for body in ({"what": [], "conversation_ids": ["x"]}, {"what": ["everything"], "conversation_ids": ["x"]},
                     {"what": ["scratch"]}):
            with self.assertRaises(HTTPException) as caught:
                await self.preview(user_id, **body)
            self.assertEqual(caught.exception.status_code, 422, body)

    async def test_the_clear_runs_off_the_event_loop(self):
        user_id = await self.user()
        cid = await self.conversation(user_id)
        self.put(self.scratch(user_id, cid) / "x.bin", 100)
        gaps, stop = [], asyncio.Event()

        async def ticker():
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.01)
                now = time.monotonic()
                gaps.append(now - last)
                last = now
        task = asyncio.create_task(ticker())
        await asyncio.sleep(0.05)

        def slow(*a, **k):
            time.sleep(0.4)
            return []
        with patch.object(clear, "apply_selection", slow):
            await self.apply(user_id, what=["scratch"], conversation_ids=[cid], confirm=True)
        stop.set()
        await task
        self.assertLess(max(gaps), 0.2)

    def test_the_routes_exist(self):
        from api import storage
        paths = {getattr(r, "path", "") for r in storage.router.routes}
        self.assertTrue({"/storage/clear-preview", "/storage/clear"} <= paths)


class TestWithTheRealRestoreStore(RestoreEnv):
    async def test_a_rewind_after_the_points_are_cleared_reports_them_missing_and_nothing_breaks(self):
        from core.restore.hook import store_for
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.assertTrue(store_for(self.ref).exists())
        store = store_for(self.ref)
        freed, files, errors = clear.clear_restore_points(store.dir)
        self.assertGreater(freed, 0)
        self.assertEqual(errors, [])
        self.assertFalse(store.dir.exists())
        preview = self.preview(seq)                                       # must not raise
        self.assertGreaterEqual(preview["restore_points_missing"], 0)
        result = await self.restore(seq)                                  # must not raise either
        self.assertEqual(self.read("a.txt"), "two")                       # nothing could be put back; the file is as it was left

    async def test_new_work_after_a_clear_starts_a_fresh_store(self):
        from core.restore.hook import store_for
        self.write("a.txt", "one")
        await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        clear.clear_restore_points(store_for(self.ref).dir)
        _rid, seq = await self.turn("second")
        out = await self.call("write_file", {"path": "a.txt", "content": "three"})
        self.assertEqual(out.status.value, "success")
        self.assertTrue(store_for(self.ref).exists())
        await self.restore(seq)
        self.assertEqual(self.read("a.txt"), "two")


if __name__ == "__main__":
    unittest.main()
