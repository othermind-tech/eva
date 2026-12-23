# tests/test_storage_unit.py
"""
H-01: where the disk space goes, and a floor under the free space.

  * core/storage/disk_guard.py   the free-disk floor (H-01a): the check, the settings, the fail-open rule, the 507 dependency,
                                 and the dispatcher refusing a write (file tool, shell) below the floor while reads go on
  * core/storage/usage.py        the read-only measurement (H-01c): the walk and its budget, links, exclusions, the sectors
  * api/storage.py               GET /projects/{id}/storage and GET /storage

Run with:
    pytest tests/test_storage_unit.py -v
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import shutil
import tempfile
import threading
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from core.storage import disk_guard, usage
from tests.restore_support import RestoreEnv

MB = 1024 * 1024


def disk(free_mb, total_mb=100_000):
    return patch("core.storage.disk_guard.shutil.disk_usage", return_value=(total_mb * MB, (total_mb - free_mb) * MB, free_mb * MB))


class TestTheFloor(unittest.TestCase):
    def test_below_the_floor_is_refused_with_the_numbers(self):
        with disk(500), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            message = disk_guard.check()
        self.assertIn("500 MB free", message)
        self.assertIn("2048 MB", message)
        self.assertNotIn("EVA_MIN_FREE_DISK_MB", message)           # shown to the user: no developer settings

    def test_at_or_above_the_floor_is_allowed(self):
        with patch("config.settings.MIN_FREE_DISK_MB", 2048):
            with disk(2048):
                self.assertIsNone(disk_guard.check())
            with disk(50_000):
                self.assertIsNone(disk_guard.check())
            with disk(2047):
                self.assertIsNotNone(disk_guard.check())

    def test_zero_switches_the_guard_off(self):
        with disk(1), patch("config.settings.MIN_FREE_DISK_MB", 0):
            self.assertIsNone(disk_guard.check())

    def test_a_disk_that_cannot_be_measured_never_blocks(self):
        with patch("core.storage.disk_guard.shutil.disk_usage", side_effect=OSError("no such volume")), \
                patch("config.settings.MIN_FREE_DISK_MB", 2048):
            self.assertIsNone(disk_guard.check())
            self.assertIsNone(disk_guard.usage())

    def test_the_default_floor_is_two_gigabytes(self):
        import config.settings as settings
        self.assertEqual(settings.MIN_FREE_DISK_MB, 2048)

    def test_a_folder_that_does_not_exist_yet_is_measured_through_its_parent(self):
        with disk(10_000):
            info = disk_guard.usage(os.path.join(tempfile.gettempdir(), "eva-q-no-such", "deeper"))
        self.assertEqual(info["free_bytes"], 10_000 * MB)


class TestTheUploadDependency(unittest.IsolatedAsyncioTestCase):
    async def test_a_full_disk_is_507(self):
        with disk(100), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            with self.assertRaises(HTTPException) as caught:
                await disk_guard.require_free_disk()
        self.assertEqual(caught.exception.status_code, 507)
        self.assertIn("Not enough free disk space", caught.exception.detail)

    async def test_room_is_fine(self):
        with disk(50_000), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            self.assertIsNone(await disk_guard.require_free_disk())

    def test_the_three_upload_routes_carry_it_and_nothing_else_does(self):
        from api import attachments, projects
        carrying = set()
        for router in (attachments.router, projects.router):
            for route in router.routes:
                if disk_guard.require_free_disk in [d.dependency for d in getattr(route, "dependencies", [])]:
                    carrying.add(route.endpoint.__name__)
        self.assertEqual(carrying, {"upload_attachment", "upload_project_knowledge", "upload_project_file"})


class TestTheDispatcher(RestoreEnv):
    async def test_a_file_write_does_not_start_below_the_floor(self):
        with disk(100), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            out = await self.call("write_file", {"path": "a.txt", "content": "hello"})
        self.assertEqual(out.status.value, "failure")
        self.assertIn("Not enough free disk space", out.error_message)
        self.assertFalse(os.path.exists(self.p("a.txt")))

    async def test_a_shell_command_does_not_start_below_the_floor(self):
        with disk(100), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            out = await self.call("shell", {"cmd": ["python", "-c", "print(1)"], "cwd": self.root, "timeout": 30})
        self.assertEqual(out.status.value, "failure")
        self.assertIn("Not enough free disk space", out.error_message)

    async def test_reading_is_never_refused(self):
        self.write("a.txt", "kept")
        with disk(100), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            out = await self.call("read_file", {"path": "a.txt"})
        self.assertEqual(out.status.value, "success")

    async def test_deleting_is_never_refused_so_room_can_be_made(self):
        self.write("a.txt", "x")
        with disk(100), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            out = await self.call("delete_file", {"path": "a.txt"})
        self.assertEqual(out.status.value, "success")

    async def test_with_room_a_write_goes_through(self):
        with disk(50_000), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            out = await self.call("write_file", {"path": "a.txt", "content": "hello"})
        self.assertEqual(out.status.value, "success")
        self.assertEqual(self.read("a.txt"), "hello")


class _Tree(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="eva-st-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def put(self, rel, size):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        return p

    def budget(self, entries=10_000, seconds=30):
        return usage.Budget(max_entries=entries, max_seconds=seconds)


class TestTheWalk(_Tree):
    def test_it_adds_up_bytes_and_files_recursively(self):
        self.put("a.txt", 100)
        self.put("sub/b.txt", 250)
        self.put("sub/deeper/c.txt", 50)
        m = usage.measure_tree(self.root, self.budget())
        self.assertEqual((m.bytes, m.files, m.truncated), (400, 3, False))
        self.assertGreater(m.newest, 0)

    def test_a_missing_folder_is_zero(self):
        m = usage.measure_tree(self.root / "nope", self.budget())
        self.assertEqual((m.bytes, m.files, m.truncated), (0, 0, False))

    def test_top_level_names_can_be_left_out_but_not_deeper_ones(self):
        self.put("keep.txt", 10)
        self.put("skip/big.txt", 1000)
        self.put("other/skip/nested.txt", 5)
        m = usage.measure_tree(self.root, self.budget(), exclude_top=("skip",))
        self.assertEqual(m.bytes, 15)

    def test_links_are_not_followed(self):
        outside = pathlib.Path(tempfile.mkdtemp(prefix="eva-st-out-"))
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "huge.bin").write_bytes(b"x" * 5000)
        self.put("real.txt", 7)
        try:
            os.symlink(outside, self.root / "link", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")
        self.assertEqual(usage.measure_tree(self.root, self.budget()).bytes, 7)

    def test_a_windows_junction_is_not_followed(self):
        import subprocess
        if os.name != "nt":
            self.skipTest("junctions are Windows only")
        outside = pathlib.Path(tempfile.mkdtemp(prefix="eva-st-out-"))
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "huge.bin").write_bytes(b"x" * 5000)
        self.put("real.txt", 7)
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / "junction"), str(outside)], capture_output=True)
        if made.returncode != 0:
            self.skipTest("a junction could not be created here")
        self.assertEqual(usage.measure_tree(self.root, self.budget()).bytes, 7)

    def test_a_walk_that_runs_out_of_entries_says_so(self):
        for i in range(30):
            self.put(f"f{i}.txt", 1)
        budget = self.budget(entries=10)
        m = usage.measure_tree(self.root, budget)
        self.assertTrue(m.truncated)
        self.assertTrue(budget.truncated)
        self.assertLess(m.files, 30)

    def test_a_stop_request_ends_the_walk(self):
        for i in range(30):
            self.put(f"f{i}.txt", 1)
        budget = self.budget()
        budget.stop.set()
        m = usage.measure_tree(self.root, budget)
        self.assertTrue(m.truncated)
        self.assertEqual(m.files, 0)

    def test_the_budget_counts_across_folders(self):
        for i in range(8):
            self.put(f"a/f{i}.txt", 1)
            self.put(f"b/f{i}.txt", 1)
        budget = self.budget(entries=12)
        first = usage.measure_tree(self.root / "a", budget)
        second = usage.measure_tree(self.root / "b", budget)
        self.assertFalse(first.truncated)
        self.assertTrue(second.truncated)


class TestTheSectors(_Tree):
    def test_per_conversation_gives_one_item_each_and_the_total(self):
        self.put("c1/a.txt", 100)
        self.put("c2/a.txt", 300)
        total, items = usage.per_conversation(self.root, self.budget())
        self.assertEqual(total.bytes, 400)
        self.assertEqual({i["id"]: i["bytes"] for i in items}, {"c1": 100, "c2": 300})

    def test_a_sector_lists_its_biggest_conversations_first_and_caps_them(self):
        items = [{"id": f"c{i}", "bytes": i, "files": 1, "last_modified": None} for i in range(25)]
        s = usage.sector("scratch", "Scratch", usage.Measure(bytes=300, files=25), items=items)
        self.assertEqual(len(s["top"]), usage.TOP_ITEMS)
        self.assertEqual(s["top"][0]["id"], "c24")
        self.assertEqual(s["items"], 25)

    def test_records_and_restore_points_are_separated(self):
        self.put("c1/0001.jsonl", 1000)
        self.put("c1/blobs/ab", 500)
        self.put("c1/restore/restore.db", 4000)
        self.put("c2/0001.jsonl", 200)
        records, restore = usage._record_sectors(self.root, self.budget())
        self.assertEqual((records["bytes"], restore["bytes"]), (1700, 4000))
        self.assertEqual([i["id"] for i in restore["top"]], ["c1"])

    def test_the_total_leaves_out_a_folder_of_the_users_own(self):
        sectors = [{"bytes": 100, "external": False}, {"bytes": 9000, "external": True}, {"bytes": 20}]
        self.assertEqual(usage.total_of(sectors), 120)


class TestProjectSectors(unittest.TestCase):
    def setUp(self):
        self.ws = pathlib.Path(tempfile.mkdtemp(prefix="eva-ws-"))
        self.tr = pathlib.Path(tempfile.mkdtemp(prefix="eva-tr-"))
        self.addCleanup(shutil.rmtree, self.ws, True)
        self.addCleanup(shutil.rmtree, self.tr, True)
        self.user, self.pid = "u1", "p1"
        self.proj = self.ws / self.user / "projects" / self.pid
        patcher1 = patch("config.settings.WORKSPACE_ROOT", str(self.ws))
        patcher2 = patch("core.record.layout.TRANSCRIPTS_DIR", str(self.tr))
        patcher1.start(); patcher2.start()
        self.addCleanup(patcher1.stop); self.addCleanup(patcher2.stop)

    def put(self, base, rel, size):
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)

    def budget(self):
        return usage.Budget(max_entries=100_000, max_seconds=30)

    def by_key(self, sectors):
        return {s["key"]: s for s in sectors}

    def test_a_managed_project_is_split_by_where_each_thing_lives(self):
        self.put(self.proj, "report.md", 10)
        self.put(self.proj, ".eva/project.eva", 20)
        self.put(self.proj, "files/up.png", 300)
        self.put(self.proj, "knowledge/doc.pdf", 4000)
        self.put(self.proj, "conversations/c1/out.txt", 50000)
        rec = self.tr / self.user / "projects" / self.pid / "conversations" / "c1"
        self.put(rec, "0001.jsonl", 600000)
        self.put(rec, "restore/restore.db", 7000000)
        out = self.by_key(usage.project_sectors(self.user, self.pid, str(self.proj), False, self.budget()))
        self.assertEqual({k: v["bytes"] for k, v in out.items()},
                         {"workspace": 10, "notes": 20, "scratch_space": 0, "uploads": 300, "knowledge": 4000, "scratch": 50000,
                          "records": 600000, "restore_points": 7000000})
        self.assertEqual(usage.total_of(list(out.values())), 10 + 20 + 300 + 4000 + 50000 + 600000 + 7000000)

    def test_an_external_project_shows_its_folder_but_does_not_count_it(self):
        external = pathlib.Path(tempfile.mkdtemp(prefix="eva-ext-"))
        self.addCleanup(shutil.rmtree, external, True)
        self.put(external, "src/main.py", 9000)
        self.put(external, ".eva/project.eva", 40)
        self.put(self.proj, "files/up.png", 300)
        sectors = usage.project_sectors(self.user, self.pid, str(external), True, self.budget())
        out = self.by_key(sectors)
        self.assertEqual((out["workspace"]["bytes"], out["workspace"]["external"]), (9000, True))
        self.assertEqual(out["notes"]["bytes"], 40)
        self.assertEqual(usage.total_of(sectors), 40 + 300)

    def test_another_projects_files_are_not_counted(self):
        self.put(self.ws / self.user / "projects" / "other", "big.bin", 99999)
        out = self.by_key(usage.project_sectors(self.user, self.pid, str(self.proj), False, self.budget()))
        self.assertEqual(sum(s["bytes"] for s in out.values()), 0)

    def test_the_account_sectors_cover_what_is_outside_projects(self):
        root = self.ws / self.user
        self.put(root, "files/lib.pdf", 100)
        self.put(root, "workspace/scratch.txt", 200)
        self.put(root, "conversations/c9/out.txt", 300)
        self.put(root, "skills/s/SKILL.md", 40)
        self.put(root, "memory/m.txt", 60)
        self.put(self.tr / self.user, "conversations/c9/0001.jsonl", 500)
        self.put(self.tr / self.user, "daemons/d1/runs/r1/0001.jsonl", 700)
        out = self.by_key(usage.account_sectors(self.user, self.budget()))
        self.assertEqual({k: v["bytes"] for k, v in out.items()},
                         {"uploads": 100, "sandbox": 200, "scratch": 300, "settings_data": 100, "records": 500,
                          "restore_points": 0, "daemon_runs": 700})


class TestTheEndpoints(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ws = pathlib.Path(tempfile.mkdtemp(prefix="eva-ws-"))
        self.tr = pathlib.Path(tempfile.mkdtemp(prefix="eva-tr-"))
        self.addCleanup(shutil.rmtree, self.ws, True)
        self.addCleanup(shutil.rmtree, self.tr, True)
        for target, value in (("config.settings.WORKSPACE_ROOT", str(self.ws)), ("core.record.layout.TRANSCRIPTS_DIR", str(self.tr))):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    async def make(self, name="proj", external_path=None):
        from core.db.models import User
        from core.db.repository import ProjectRepo
        from core.db.session import AsyncSessionLocal
        user_id = f"st-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
            managed = self.ws / user_id / "projects" / "tmp"
            project = await ProjectRepo.create(db, user_id=user_id, name=name, workspace_path=external_path or str(managed))
        return user_id, project

    def put(self, path, size):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)

    async def test_the_project_report_has_the_sectors_the_total_and_the_disk(self):
        from api import storage
        user_id, project = await self.make()
        managed = self.ws / user_id / "projects" / project.id
        self.put(managed / "files" / "a.bin", 2000)
        self.put(managed / "conversations" / "c1" / "x.txt", 500)
        with disk(50_000):
            out = await storage.project_storage(project.id, auth={"user_id": user_id})
        keys = [s.key for s in out.sectors]
        self.assertEqual(keys, ["workspace", "notes", "scratch_space", "uploads", "knowledge", "scratch", "records", "restore_points"])
        self.assertEqual(out.total_bytes, 2500)
        self.assertEqual({s.key: s.bytes for s in out.sectors}["uploads"], 2000)
        self.assertEqual((out.disk.free_bytes, out.disk.below_floor, out.truncated), (50_000 * MB, False, False))

    async def test_titles_are_filled_in_for_the_biggest_conversations(self):
        from api import storage
        from core.db.repository import DBRepo
        from core.db.session import AsyncSessionLocal
        user_id, project = await self.make()
        async with AsyncSessionLocal() as db:
            conv = await DBRepo.create_conversation(db, user_id=user_id, title="Build the thing", project_id=project.id)
        self.put(self.ws / user_id / "projects" / project.id / "conversations" / conv.id / "x.txt", 900)
        out = await storage.project_storage(project.id, auth={"user_id": user_id})
        scratch = [s for s in out.sectors if s.key == "scratch"][0]
        self.assertEqual((scratch.top[0].id, scratch.top[0].name, scratch.top[0].bytes), (conv.id, "Build the thing", 900))

    async def test_another_users_project_is_not_found(self):
        from api import storage
        owner, project = await self.make()
        intruder, _ = await self.make("other")
        with self.assertRaises(HTTPException) as caught:
            await storage.project_storage(project.id, auth={"user_id": intruder})
        self.assertEqual(caught.exception.status_code, 404)

    async def test_an_external_folder_is_listed_but_kept_out_of_the_total(self):
        from api import storage
        external = pathlib.Path(tempfile.mkdtemp(prefix="eva-ext-"))
        self.addCleanup(shutil.rmtree, external, True)
        self.put(external / "src" / "big.py", 8000)
        user_id, project = await self.make(external_path=str(external))
        out = await storage.project_storage(project.id, auth={"user_id": user_id})
        ws = [s for s in out.sectors if s.key == "workspace"][0]
        self.assertEqual((ws.bytes, ws.external), (8000, True))
        self.assertEqual(out.total_bytes, 0)

    async def test_a_report_that_ran_out_of_budget_says_so(self):
        from api import storage
        user_id, project = await self.make()
        managed = self.ws / user_id / "projects" / project.id
        for i in range(30):
            self.put(managed / "files" / f"f{i}.bin", 10)
        with patch.object(storage, "STORAGE_REPORT_MAX_ENTRIES", 10):
            out = await storage.project_storage(project.id, auth={"user_id": user_id})
        self.assertTrue(out.truncated)
        self.assertTrue([s for s in out.sectors if s.key == "uploads"][0].truncated)

    async def test_the_disk_block_shows_when_the_floor_is_crossed(self):
        from api import storage
        user_id, project = await self.make()
        with disk(100), patch("config.settings.MIN_FREE_DISK_MB", 2048):
            out = await storage.project_storage(project.id, auth={"user_id": user_id})
        self.assertEqual((out.disk.below_floor, out.disk.floor_bytes), (True, 2048 * MB))

    async def test_the_account_report_has_a_line_per_project_and_the_shared_files(self):
        from api import storage
        user_id, a = await self.make("a")
        self.put(self.ws / user_id / "projects" / a.id / "files" / "x.bin", 1000)
        self.put(self.ws / user_id / "files" / "lib.bin", 400)
        out = await storage.account_storage(auth={"user_id": user_id})
        self.assertEqual([(p.project_id, p.bytes) for p in out.projects], [(a.id, 1000)])
        self.assertEqual({s.key: s.bytes for s in out.sectors}["uploads"], 400)
        self.assertEqual(out.total_bytes, 1400)
        self.assertIn("database_bytes", out.app)
        self.assertIn("logs_bytes", out.app)

    async def test_the_walk_runs_off_the_event_loop(self):
        from api import storage
        user_id, project = await self.make()
        import time

        def slow(*a, **k):
            time.sleep(0.4)
            return []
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
        with patch.object(usage, "project_sectors", slow):
            await storage.project_storage(project.id, auth={"user_id": user_id})
        stop.set()
        await task
        self.assertLess(max(gaps), 0.2)

    def test_both_routes_exist_and_main_includes_the_router(self):
        from api import storage
        paths = {getattr(r, "path", "") for r in storage.router.routes}
        self.assertEqual(paths, {"/storage", "/projects/{project_id}/storage", "/storage/clear-preview", "/storage/clear"})
        main_source = (pathlib.Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
        self.assertIn("app.include_router(storage_router)", main_source)


if __name__ == "__main__":
    unittest.main()
