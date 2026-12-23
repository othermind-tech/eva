# tests/test_restore_hook_unit.py
"""
TR-09: the dispatcher hook and the restore, with the real dispatcher, the real file tools and real files.

  * capture     a before-image once per turn per path; a created file is "absent"; a deleted folder keeps its files
  * limits      protected, too large and full-store paths are marked, never copied; the edit still goes ahead
  * strict      RESTORE_STRICT refuses a call whose restore point cannot be saved
  * restore     the earliest turn wins; conflicts are listed and can be skipped; a safety copy is taken; undo puts it back
  * rejection   a call the user refuses leaves no restore point; a daemon run (no conversation) is not tracked
  * effects     an `effect` record says what changed; a call that changed nothing leaves none

Run with:
    pytest tests/test_restore_hook_unit.py -v
"""

from __future__ import annotations

import os
from unittest.mock import patch

from core.restore import capture, service
from core.restore.hook import store_for
from tests.restore_support import RestoreEnv


class TestCapture(RestoreEnv):
    async def test_an_edit_is_restorable_and_the_file_goes_back(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.assertEqual(self.read("a.txt"), "two")
        pv = self.preview(seq)
        self.assertTrue(pv["has_changes"])
        self.assertEqual([f["action"] for f in pv["files"]], ["restore"])
        out = await self.restore(seq)
        self.assertEqual(out["files"][0]["status"], "restored")
        self.assertEqual(self.read("a.txt"), "one")

    async def test_a_created_file_is_deleted_by_the_restore(self):
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "new.txt", "content": "hi"})
        out = await self.restore(seq)
        self.assertEqual(out["files"][0]["status"], "deleted")
        self.assertFalse(os.path.exists(self.p("new.txt")))

    async def test_only_the_first_change_in_a_turn_is_saved(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        await self.call("edit_file", {"path": "a.txt", "old_string": "two", "new_string": "three"})
        rows = store_for(self.ref).manifest()
        self.assertEqual(len(rows), 1)
        await self.restore(seq)
        self.assertEqual(self.read("a.txt"), "one")

    async def test_a_deleted_file_comes_back(self):
        self.write("a.txt", "keep me")
        _rid, seq = await self.turn()
        await self.call("delete_file", {"path": "a.txt"})
        self.assertFalse(os.path.exists(self.p("a.txt")))
        await self.restore(seq)
        self.assertEqual(self.read("a.txt"), "keep me")

    async def test_a_deleted_folder_comes_back_with_its_files(self):
        self.write("d/x.txt", "x")
        self.write("d/sub/y.txt", "y")
        os.makedirs(self.p("d", "empty"))
        _rid, seq = await self.turn()
        await self.call("delete_file", {"path": "d", "recursive": True})
        self.assertFalse(os.path.exists(self.p("d")))
        await self.restore(seq)
        self.assertEqual(self.read("d/x.txt"), "x")
        self.assertEqual(self.read("d/sub/y.txt"), "y")
        self.assertTrue(os.path.isdir(self.p("d", "empty")))

    async def test_binary_content_survives_byte_for_byte(self):
        data = bytes(range(256)) * 300
        self.write("b.bin", data, binary=True)
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "b.bin", "content": "text now"})
        await self.restore(seq)
        with open(self.p("b.bin"), "rb") as fh:
            self.assertEqual(fh.read(), data)

    async def test_the_earliest_turn_wins_when_a_file_changed_in_two_turns(self):
        self.write("a.txt", "v0")
        _r1, s1 = await self.turn("one")
        await self.call("write_file", {"path": "a.txt", "content": "v1"})
        _r2, s2 = await self.turn("two")
        await self.call("write_file", {"path": "a.txt", "content": "v2"})
        await self.restore(s2)
        self.assertEqual(self.read("a.txt"), "v1")
        await self.restore(s1)
        self.assertEqual(self.read("a.txt"), "v0")

    async def test_a_restore_to_a_later_turn_leaves_earlier_changes_alone(self):
        self.write("a.txt", "v0")
        self.write("b.txt", "b0")
        _r1, s1 = await self.turn("one")
        await self.call("write_file", {"path": "a.txt", "content": "v1"})
        _r2, s2 = await self.turn("two")
        await self.call("write_file", {"path": "b.txt", "content": "b1"})
        await self.restore(s2)
        self.assertEqual(self.read("a.txt"), "v1")
        self.assertEqual(self.read("b.txt"), "b0")

    async def test_a_turn_that_a_rewind_removed_is_not_restored_again(self):
        from core.record import view
        self.write("a.txt", "v0")
        r1, s1 = await self.turn("one")
        await self.call("write_file", {"path": "a.txt", "content": "v1"})
        r2, s2 = await self.turn("two")
        await self.call("write_file", {"path": "a.txt", "content": "v2"})
        await self.restore(s2)
        await view.truncate_from(self.ref, r2)                    # the cut TR-08 makes
        await self.turn("three")
        pv = self.preview(s1)
        self.assertEqual([f["path"] for f in pv["files"]], [os.path.abspath(self.p("a.txt"))])
        await self.restore(s1)
        self.assertEqual(self.read("a.txt"), "v0")

    async def test_a_removed_turns_restore_point_is_never_applied_to_later_work(self):
        from core.record import view
        self.write("a.txt", "v0")
        _r1, s1 = await self.turn("one")
        r2, s2 = await self.turn("two")
        await self.call("write_file", {"path": "a.txt", "content": "v2"})
        await self.restore(s2)
        await view.truncate_from(self.ref, r2)
        await self.turn("three")
        self.write("a.txt", "what the user wrote afterwards")      # nothing live ever changed this file
        pv = self.preview(s1)
        self.assertEqual(pv["files"], [])
        self.assertFalse(pv["has_changes"])
        await self.restore(s1)
        self.assertEqual(self.read("a.txt"), "what the user wrote afterwards")

    async def test_an_unchanged_file_is_not_listed(self):
        self.write("a.txt", "same")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "same"})
        pv = self.preview(seq)
        self.assertEqual(pv["files"], [])
        self.assertFalse(pv["has_changes"])
        self.assertEqual(self.effects(seq), [])                   # nothing changed, so no effect record

    async def test_a_failed_edit_leaves_no_effect(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("edit_file", {"path": "a.txt", "old_string": "zzz", "new_string": "y"})
        self.assertEqual(self.effects(seq), [])

    async def test_the_effect_record_names_the_change(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        await self.call("write_file", {"path": "n.txt", "content": "new"})
        effects = self.effects(seq)
        self.assertEqual([e["kind"] for e in effects], ["file", "file"])
        self.assertTrue(all(e["undoable"] for e in effects))
        self.assertEqual(effects[0]["paths"][0]["action"], "changed")
        self.assertEqual(effects[1]["paths"][0]["action"], "created")
        self.assertIn("a.txt", effects[0]["line"])

    async def test_nothing_is_tracked_for_a_read(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("read_file", {"path": "a.txt"})
        self.assertFalse(store_for(self.ref).exists())


class TestLimits(RestoreEnv):
    protected_paths = ["secret/"]

    async def test_a_protected_file_is_never_copied_and_is_listed_as_not_restored(self):
        self.write(".env", "TOKEN=abc")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": ".env", "content": "TOKEN=zzz"})
        store = store_for(self.ref)
        rows = store.manifest()
        self.assertEqual(rows[0]["state"], "no_image")
        self.assertEqual(rows[0]["reason"], "protected")
        self.assertIsNone(rows[0]["hash"])
        pv = self.preview(seq)
        self.assertEqual(pv["not_restored"][0]["reason"], "protected")
        await self.restore(seq)
        self.assertEqual(self.read(".env"), "TOKEN=zzz")           # never touched by a restore

    async def test_the_users_own_patterns_count_too(self):
        self.write("secret/key.txt", "k")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "secret/key.txt", "content": "k2"})
        self.assertEqual(store_for(self.ref).manifest()[0]["reason"], "protected")

    async def test_a_new_protected_file_is_marked_not_absent(self):
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": ".env.local", "content": "A=1"})
        self.assertEqual(store_for(self.ref).manifest()[0]["reason"], "protected")
        await self.restore(seq)
        self.assertTrue(os.path.exists(self.p(".env.local")))      # not deleted either

    async def test_a_file_over_the_size_limit_is_marked_and_the_edit_goes_ahead(self):
        self.write("big.txt", "x" * 5000)
        _rid, seq = await self.turn()
        with patch("config.settings.RESTORE_MAX_FILE_BYTES", 1000):
            await self.call("write_file", {"path": "big.txt", "content": "small"})
        self.assertEqual(self.read("big.txt"), "small")
        row = store_for(self.ref).manifest()[0]
        self.assertEqual((row["state"], row["reason"]), ("no_image", "too_large"))
        pv = self.preview(seq)
        self.assertEqual(pv["restore_points_missing"], 1)

    async def test_a_full_store_marks_further_files(self):
        self.write("a.txt", "a" * 400)
        self.write("b.txt", "b" * 400)
        _rid, seq = await self.turn()
        with patch("config.settings.RESTORE_MAX_STORE_BYTES", 300):
            await self.call("write_file", {"path": "a.txt", "content": "1"})
            await self.call("write_file", {"path": "b.txt", "content": "2"})
        reasons = {r["reason"] for r in store_for(self.ref).manifest()}
        self.assertEqual(reasons, {"store_full"})

    async def test_a_folder_over_the_cap_is_marked_as_one(self):
        for i in range(5):
            self.write(f"d/f{i}.txt", "x")
        _rid, seq = await self.turn()
        with patch("config.settings.RESTORE_MAX_DIR_FILES", 3):
            await self.call("delete_file", {"path": "d", "recursive": True})
        rows = store_for(self.ref).manifest()
        self.assertEqual([(r["state"], r["reason"]) for r in rows], [("no_image", "dir_too_big")])

    async def test_strict_mode_refuses_a_call_whose_restore_point_cannot_be_saved(self):
        self.write("a.txt", "one")
        await self.turn()
        with patch("config.settings.RESTORE_STRICT", True), \
                patch("core.restore.capture.capture_path", side_effect=OSError("disk full")):
            result = await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.assertEqual(self.read("a.txt"), "one")
        self.assertEqual(result.status.value.lower(), "failure")
        self.assertIn("Not run", result.error_message)

    async def test_by_default_a_capture_failure_does_not_stop_the_edit(self):
        self.write("a.txt", "one")
        await self.turn()
        with patch("core.restore.capture.capture_path", side_effect=OSError("disk full")):
            result = await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.assertEqual(self.read("a.txt"), "two")
        self.assertEqual(result.status.value.lower(), "success")
        self.assertEqual(store_for(self.ref).manifest()[0]["reason"], "capture_failed")

    async def test_switched_off_means_nothing_is_saved(self):
        self.write("a.txt", "one")
        await self.turn()
        with patch("config.settings.RESTORE_ENABLED", False):
            await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.assertFalse(store_for(self.ref).exists())


class TestWhoIsTracked(RestoreEnv):
    async def test_a_refused_call_leaves_no_restore_point(self):
        from core.tools.user_registry import UserToolRegistry  # noqa: F401
        from config.settings import set_user_session
        set_user_session(self.user, provider="p", model="m", tool_approval_mode="always_ask", protected_paths=[])
        self.write("a.txt", "one")
        await self.turn()
        result = await self.call("write_file", {"path": "a.txt", "content": "two"}, answer=False)
        self.assertEqual(self.read("a.txt"), "one")
        self.assertFalse(store_for(self.ref).exists())
        self.assertEqual(result.status.value.lower(), "failure")

    async def test_a_run_with_no_conversation_is_not_tracked(self):
        self.write("a.txt", "one")
        await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"}, execution=self.execution(conversation_id=None))
        self.assertFalse(store_for(self.ref).exists())

    async def test_a_subagent_sharing_the_conversation_is_tracked_in_it(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"},
                        execution=self.execution(caller_agent_name="researcher"))
        await self.restore(seq)
        self.assertEqual(self.read("a.txt"), "one")


class TestConflictsAndSafety(RestoreEnv):
    async def test_a_file_changed_by_someone_else_is_a_conflict(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.write("a.txt", "the user edited this")
        pv = self.preview(seq)
        self.assertEqual(pv["conflicts"], [os.path.abspath(self.p("a.txt"))])
        self.assertTrue(pv["files"][0]["conflict"])

    async def test_a_file_eva_left_alone_is_not_a_conflict(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.assertEqual(self.preview(seq)["conflicts"], [])

    async def test_a_conflict_can_be_skipped_and_is_then_left_as_it_is(self):
        self.write("a.txt", "one")
        self.write("b.txt", "b1")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        await self.call("write_file", {"path": "b.txt", "content": "b2"})
        self.write("a.txt", "the user edited this")
        out = await self.restore(seq, skip_paths=[self.p("a.txt")])
        self.assertEqual(self.read("a.txt"), "the user edited this")
        self.assertEqual(self.read("b.txt"), "b1")
        self.assertEqual(out["conflicts_skipped"], [os.path.abspath(self.p("a.txt"))])

    async def test_a_conflict_that_is_not_skipped_is_overwritten_after_a_safety_copy(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.write("a.txt", "the user edited this")
        out = await self.restore(seq)
        self.assertEqual(self.read("a.txt"), "one")
        undo = await service.undo_restore(self.ref, out["restore_id"], user_id=self.user)
        self.assertEqual(undo["status"], "undone")
        self.assertEqual(self.read("a.txt"), "the user edited this")

    async def test_undoing_a_restore_puts_back_created_files_and_deleted_ones(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        await self.call("write_file", {"path": "n.txt", "content": "new"})
        out = await self.restore(seq)
        self.assertFalse(os.path.exists(self.p("n.txt")))
        await service.undo_restore(self.ref, out["restore_id"], user_id=self.user)
        self.assertEqual(self.read("a.txt"), "two")
        self.assertEqual(self.read("n.txt"), "new")

    async def test_undoing_twice_does_nothing_the_second_time(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        out = await self.restore(seq)
        await service.undo_restore(self.ref, out["restore_id"], user_id=self.user)
        again = await service.undo_restore(self.ref, out["restore_id"], user_id=self.user)
        self.assertEqual(again["status"], "already_undone")

    async def test_an_unknown_restore_id_is_reported(self):
        await self.turn()
        out = await service.undo_restore(self.ref, "nope", user_id=self.user)
        self.assertEqual(out["status"], "unknown")

    async def test_a_second_restore_finds_nothing_left_to_do(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        await self.restore(seq)
        self.assertFalse(self.preview(seq)["has_changes"])

    async def test_files_off_restores_nothing_on_disk(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        out = await self.restore(seq, files=False)
        self.assertEqual(out["files"], [])
        self.assertEqual(self.read("a.txt"), "two")

    async def test_a_preview_changes_nothing(self):
        self.write("a.txt", "one")
        _rid, seq = await self.turn()
        await self.call("write_file", {"path": "a.txt", "content": "two"})
        self.preview(seq)
        self.assertEqual(self.read("a.txt"), "two")
        self.assertEqual(store_for(self.ref).list_restores(), [])
