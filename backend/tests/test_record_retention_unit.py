# tests/test_record_retention_unit.py
"""
TR-07 phase 3 / TR-09: what the record keeps, and for how long (core/record/retention.py).

  * the purge        records a rewind, edit or retry superseded are replaced by tombstones once every revert covering them is
                     older than the window AND settled (a live user message follows); revert records stay; a segment that is
                     wholly superseded and not the newest is deleted; blobs nothing refers to go
  * safety           nothing live changes: the message list, the history the model reads, the next sequence number and the next
                     turn number are the same; an undoable rewind, an undone one and a conversation with no revert are left alone;
                     a second run changes nothing; the newest segment is rewritten under the writer's lock
  * restore points   captures anchored at purged turns and the safety copies of a purged rewind go on the same clock; those of
                     live turns stay
  * daemon runs      the newest N kept; a failed or gated run kept longer
  * the pass         every user's conversations (flat and in projects) and daemons, one broken folder does not stop it,
                     and the cleanup task runs it

Run with:
    pytest tests/test_record_retention_unit.py -v
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from core.record import layout, retention, store as record_store, view
from core.record.backend import get_backend
from core.record.recorder import RecordWriter
from core.restore import rewind
from core.restore.store import store_for_folder
from tests.test_record_history_unit import _build
from tests.test_rewind_unit import RewindEnv

NOW = datetime.now(timezone.utc)
LATER = NOW + timedelta(days=8)                  # past the 7-day window
SOON = NOW + timedelta(days=6)                   # inside it


def raw_records(folder):
    return list(record_store.iter_records(folder))


class RetEnv(RewindEnv):
    def folder(self):
        return layout.conversation_folder(self.user, self.conv)

    def purge(self, now=LATER, **kw):
        return retention.purge_conversation(self.folder(), now=now, **kw)

    def tombstones(self):
        return [r for r in raw_records(self.folder()) if r.get("purged")]

    async def settled_rewind(self):
        """Turn one stays; turn two is rewound away; turn three is a new message (so the rewind can no longer be undone)."""
        self.write("a.txt", "original")
        r1, s1 = await self.turn_with_file("a.txt", "first", "one")
        r2, s2 = await self.turn_with_file("a.txt", "second", "two")
        await self.rewind(r2)
        r3, s3 = await self.turn("three")
        await self.answer("third")
        return r1, r2, r3, s2

    def view_state(self):
        return ([(m.id, m.role, m.content) for m in view.all_messages(self.ref)],
                [(r["id"], r["seq"], r["turn"]) for r in view.live_records(self.ref)])


class TestThePurge(RetEnv):
    async def test_nothing_is_purged_inside_the_window(self):
        await self.settled_rewind()
        before = raw_records(self.folder())
        res = self.purge(now=SOON)
        self.assertFalse(res.changed())
        self.assertEqual(raw_records(self.folder()), before)

    async def test_the_removed_turn_becomes_tombstones_after_the_window(self):
        r1, r2, r3, s2 = await self.settled_rewind()
        res = self.purge()
        self.assertGreater(res.records_purged, 0)
        stones = self.tombstones()
        self.assertTrue(all(set(t) <= {"seq", "id", "ts", "turn", "kind", "subtype", "execution_id", "purged"} for t in stones))
        self.assertIn(r2, [t["id"] for t in stones])                                  # the removed user message is a stub
        self.assertTrue(all("canon" not in t and "wire" not in t for t in stones))
        self.assertTrue(all("turn" in t and "seq" in t and "kind" in t for t in stones))       # what the counters and a forensic look need
        self.assertIn(r1, [r["id"] for r in raw_records(self.folder()) if not r.get("purged")])   # live turns untouched

    async def test_revert_records_are_never_purged(self):
        await self.settled_rewind()
        reverts = lambda: [r for r in raw_records(self.folder()) if r["kind"] == "revert"]
        before = reverts()
        self.purge()
        self.assertEqual(reverts(), before)
        self.assertTrue(before)

    async def test_what_the_user_and_the_model_see_does_not_change(self):
        await self.settled_rewind()
        before_view = self.view_state()
        before_history = (await _build(self.writer)).messages
        self.purge()
        self.assertEqual(self.view_state(), before_view)
        self.assertEqual((await _build(self.writer)).messages, before_history)

    async def test_the_next_message_gets_the_next_sequence_and_turn_number(self):
        await self.settled_rewind()
        top_seq = max(r["seq"] for r in raw_records(self.folder()))
        top_turn = max(r["turn"] for r in raw_records(self.folder()))
        self.purge()
        rid, seq = await self.turn("four")
        rec = get_backend().find(self.ref, rid)
        self.assertEqual(seq, top_seq + 1)
        self.assertEqual(rec["turn"], top_turn + 1)
        live_turns = [r["turn"] for r in view.live_records(self.ref) if r["kind"] == "user"]
        self.assertEqual(len(live_turns), len(set(live_turns)))                       # no live turn number is repeated

    async def test_a_second_run_changes_nothing(self):
        await self.settled_rewind()
        self.purge()
        snapshot = {p.name: p.read_bytes() for p in record_store.segment_files(self.folder())}
        res = self.purge()
        self.assertFalse(res.changed())
        self.assertEqual({p.name: p.read_bytes() for p in record_store.segment_files(self.folder())}, snapshot)

    async def test_a_rewind_that_can_still_be_undone_is_kept(self):
        self.write("a.txt", "original")
        await self.turn_with_file("a.txt", "first", "one")
        r2, _ = await self.turn_with_file("a.txt", "second", "two")
        await self.rewind(r2)                                   # no message after it: the undo is still offered
        self.assertFalse(self.purge(now=NOW + timedelta(days=60)).changed())
        out = await rewind.undo_rewind(self.ref, user_id=self.user)                  # and it still works
        self.assertIn("two", self.live_user_texts())

    async def test_an_undone_rewind_has_nothing_to_purge(self):
        self.write("a.txt", "original")
        await self.turn_with_file("a.txt", "first", "one")
        r2, _ = await self.turn_with_file("a.txt", "second", "two")
        await self.rewind(r2)
        await rewind.undo_rewind(self.ref, user_id=self.user)
        await self.turn("three")
        self.assertFalse(self.purge().changed())
        self.assertEqual(self.tombstones(), [])
        self.assertIn("two", self.live_user_texts())

    async def test_a_conversation_with_no_revert_is_left_alone(self):
        await self.turn("one")
        await self.answer()
        before = {p.name: p.read_bytes() for p in record_store.segment_files(self.folder())}
        self.assertFalse(self.purge().changed())
        self.assertEqual({p.name: p.read_bytes() for p in record_store.segment_files(self.folder())}, before)

    async def test_added_context_does_not_settle_a_rewind(self):
        # a user record that does not start a turn (an attachment's context) is not "the user sent another message"
        self.write("a.txt", "original")
        await self.turn_with_file("a.txt", "first", "one")
        r2, _ = await self.turn_with_file("a.txt", "second", "two")
        await self.rewind(r2)
        await self.writer.user_message("context for a file", subtype="attachment_context")
        self.assertFalse(self.purge(now=NOW + timedelta(days=60)).changed())

    async def test_a_conversation_with_no_revert_is_not_even_read(self):
        await self.turn("one")
        await self.answer()
        with patch.object(retention.record_store, "iter_records", side_effect=AssertionError("must not read")):
            self.assertFalse(self.purge().changed())

    async def test_an_edit_or_retry_cut_is_purged_too(self):
        await self.turn("one")
        await self.answer()
        r2, _ = await self.turn("two")
        await self.answer()
        await view.truncate_from(self.ref, r2)
        await self.turn("two again")
        self.assertGreater(self.purge().records_purged, 0)
        self.assertEqual(self.live_user_texts(), ["one", "two again"])

    async def test_a_compaction_that_stood_for_removed_turns_is_purged_with_them(self):
        await self.turn("one")
        await self.answer()
        r2, _ = await self.turn("two")
        await self.answer()
        last = view.last_seq(self.ref)
        await self.writer.compaction(summary_text="summary of two", covers_from_seq=1, covers_to_seq=last)
        await self.rewind(r2, mode="conversation_only")
        await self.turn("three")
        self.purge()
        self.assertNotIn("summary of two", str(raw_records(self.folder())))

    async def test_the_whole_pass_over_a_folder_is_atomic_per_segment(self):
        await self.settled_rewind()
        self.purge()
        self.assertEqual([p for p in os.listdir(self.folder()) if p.endswith(".tmp")], [])


class TestSegments(RetEnv):
    async def test_a_wholly_superseded_older_segment_is_deleted_and_the_counters_stay_right(self):
        with patch("config.settings.TRANSCRIPT_SEGMENT_MAX_RECORDS", 3):
            self.write("a.txt", "original")
            await self.turn("one")
            await self.answer("a1")
            r2, _ = await self.turn("two")
            for i in range(6):
                await self.answer(f"filler {i}")                 # spreads turn two over several segments
            await self.rewind(r2, mode="conversation_only")
            await self.turn("three")
            await self.answer("a3")
            before_files = record_store.segment_files(self.folder())
            self.assertGreater(len(before_files), 2)
            before_view = self.view_state()
            res = self.purge()
            after_files = record_store.segment_files(self.folder())
            self.assertGreaterEqual(res.segments_deleted, 1)
            self.assertLess(len(after_files), len(before_files))
            self.assertEqual(self.view_state(), before_view)
            top_seq = max(r["seq"] for r in raw_records(self.folder()))
            rid, seq = await self.turn("four")
            self.assertEqual(seq, top_seq + 1)

    async def test_the_newest_segment_is_never_deleted_even_if_it_is_all_tombstones(self):
        await self.turn("one")
        await self.answer()
        r2, _ = await self.turn("two")
        await self.answer()
        await self.rewind(r2, mode="conversation_only")
        await self.turn("three")
        files_before = record_store.segment_files(self.folder())
        self.purge()
        self.assertEqual([p.name for p in record_store.segment_files(self.folder())], [p.name for p in files_before])

    async def test_the_rewrite_happens_under_the_writers_lock(self):
        await self.settled_rewind()
        log = record_store.get_log(self.folder())
        seen = []
        real = retention._rewrite_segment

        def spy(path, purge):
            seen.append(log._lock.locked())
            return real(path, purge)

        with patch.object(retention, "_rewrite_segment", new=spy):
            self.purge()
        self.assertTrue(seen and all(seen))


class TestBlobs(RetEnv):
    async def test_blobs_of_purged_records_go_and_those_of_live_records_stay(self):
        big = "x" * (record_store._settings.TRANSCRIPT_BLOB_THRESHOLD_BYTES + 5000)
        await self.turn("one")
        live_id = await self.writer.model_call({"provider": "p", "model": "m", "text": big + " live"})
        r2, _ = await self.turn("two")
        gone_id = await self.writer.model_call({"provider": "p", "model": "m", "text": big + " gone"})
        await self.rewind(r2, mode="conversation_only")
        await self.turn("three")
        blobs = lambda: [f for _d, _s, fs in os.walk(os.path.join(self.folder(), "blobs")) for f in fs]
        self.assertEqual(len(blobs()), 2)
        res = self.purge()
        self.assertEqual(len(blobs()), 1)
        self.assertEqual(res.blobs_deleted, 1)
        live = get_backend().find(self.ref, live_id, resolve=True)
        self.assertIn("live", live["canon"]["content"])                                  # the live blob still resolves
        self.assertNotIn(gone_id, [r["id"] for r in view.live_records(self.ref)])


class TestRestorePoints(RetEnv):
    async def test_captures_of_purged_turns_are_dropped_and_those_of_live_turns_stay(self):
        r1, r2, r3, s2 = await self.settled_rewind()
        store = store_for_folder(self.folder())
        anchors_before = {c["anchor_seq"] for c in store.manifest()}
        self.assertIn(s2, anchors_before)
        res = self.purge()
        anchors_after = {c["anchor_seq"] for c in store.manifest()}
        self.assertNotIn(s2, anchors_after)
        self.assertEqual(anchors_after, anchors_before - {s2})
        self.assertGreaterEqual(res.restore_captures_dropped, 1)

    async def test_the_safety_copies_of_a_purged_rewind_are_dropped(self):
        r1, r2, r3, s2 = await self.settled_rewind()
        store = store_for_folder(self.folder())
        self.assertTrue(store.list_restores())                                        # the rewind took safety copies
        res = self.purge()
        self.assertEqual(store.list_restores(), [])
        self.assertGreaterEqual(res.restore_safety_copies_dropped, 1)

    async def test_nothing_is_dropped_inside_the_window(self):
        await self.settled_rewind()
        store = store_for_folder(self.folder())
        manifest, restores = store.manifest(), store.list_restores()
        self.purge(now=SOON)
        self.assertEqual((store.manifest(), store.list_restores()), (manifest, restores))

    async def test_the_content_nothing_refers_to_is_deleted_and_the_file_shrinks(self):
        self.write("big.bin", "A" * 600_000)
        await self.turn("one")
        r2, _ = await self.turn("two")
        await self.call("write_file", {"path": "big.bin", "content": "B" * 600_000})
        await self.answer()
        await self.rewind(r2)
        await self.turn("three")
        store = store_for_folder(self.folder())
        size_before = os.path.getsize(store.db_path)
        self.purge()
        self.assertLess(os.path.getsize(store.db_path), size_before)

    async def test_a_conversation_with_no_restore_store_is_fine(self):
        await self.turn("one")
        await self.answer()
        r2, _ = await self.turn("two")
        await self.answer()
        await self.rewind(r2, mode="conversation_only")
        await self.turn("three")
        self.assertGreater(self.purge().records_purged, 0)


class TestDaemonRuns(RetEnv):
    def runs_dir(self):
        return layout.daemon_run_folder(self.user, "d1", "x").parent

    async def make_run(self, run_id, age_days, *, error=False, gate=False):
        w = RecordWriter.for_daemon_run(self.user, "d1", run_id)
        await w.user_message("trigger")
        await w.model_call({"provider": "p", "model": "m", "text": "ok"})
        if error:
            await w.event("error", {"message": "boom"})
        if gate:
            await w.event("gate", {"kind": "approval", "decision": "approved"})
        folder = layout.daemon_run_folder(self.user, "d1", run_id)
        t = time.time() - age_days * 86400
        os.utime(folder, (t, t))
        return folder

    async def test_the_newest_fifty_are_kept_and_the_rest_removed(self):
        folders = [await self.make_run(f"r{i:03d}", age_days=100 - i * 0.01) for i in range(55)]
        removed = retention.prune_daemon_runs(self.runs_dir(), keep=50)
        self.assertEqual(removed, 5)
        self.assertEqual(len(list(self.runs_dir().iterdir())), 50)
        self.assertTrue(all(f.exists() for f in folders[-50:]))                      # the newest are the later ones

    async def test_a_failed_or_gated_run_is_kept_longer(self):
        old_ok = await self.make_run("old-ok", 60)
        old_err = await self.make_run("old-err", 60, error=True)
        old_gate = await self.make_run("old-gate", 60, gate=True)
        await self.make_run("new", 1)
        retention.prune_daemon_runs(self.runs_dir(), keep=1, protect_days=90)
        self.assertFalse(old_ok.exists())
        self.assertTrue(old_err.exists() and old_gate.exists())

    async def test_a_failed_run_is_removed_once_the_protection_ends(self):
        old_err = await self.make_run("old-err", 60, error=True)
        await self.make_run("new", 1)
        retention.prune_daemon_runs(self.runs_dir(), keep=1, protect_days=30)
        self.assertFalse(old_err.exists())

    async def test_fewer_than_the_limit_removes_nothing(self):
        for i in range(3):
            await self.make_run(f"r{i}", 200)
        self.assertEqual(retention.prune_daemon_runs(self.runs_dir(), keep=50), 0)

    async def test_a_missing_folder_is_fine(self):
        self.assertEqual(retention.prune_daemon_runs(self.runs_dir() / "nope", keep=1), 0)


class TestThePass(RetEnv):
    async def test_it_purges_flat_and_project_conversations_and_prunes_daemon_runs(self):
        await self.settled_rewind()
        proj_user_w = RecordWriter.for_conversation(self.user, "pconv", project_id="proj1")
        await proj_user_w.user_message("one")
        await proj_user_w.model_call({"provider": "p", "model": "m", "text": "a"})
        r2 = await proj_user_w.user_message("two")
        await proj_user_w.model_call({"provider": "p", "model": "m", "text": "b"})
        from core.record.backend import StreamRef
        pref = StreamRef.conversation(self.user, "pconv", "proj1")
        await view.truncate_from(pref, r2)
        await proj_user_w.user_message("two again")
        for i in range(3):
            await TestDaemonRuns.make_run(self, f"r{i}", 100 - i)
        with patch("config.settings.TRANSCRIPT_DAEMON_RUNS_KEEP", 1):
            summary = retention.run_retention(now=LATER)
        self.assertEqual(summary["conversations_scanned"], 2)
        self.assertEqual(summary["daemon_runs_removed"], 2)
        self.assertGreaterEqual(summary["records_purged"], 2)

    async def test_one_broken_folder_does_not_stop_the_pass(self):
        await self.settled_rewind()
        real = retention.purge_conversation
        calls = []

        def flaky(folder, **kw):
            calls.append(folder)
            if len(calls) == 1:
                raise RuntimeError("disk error")
            return real(folder, **kw)

        w2 = RecordWriter.for_conversation(self.user, "other")
        await w2.user_message("x")
        with patch.object(retention, "purge_conversation", new=flaky):
            summary = retention.run_retention(now=LATER)
        self.assertEqual(len(calls), 2)
        self.assertEqual(summary["conversations_scanned"], 2)

    async def test_the_cleanup_task_runs_it(self):
        from core.tasks import cleanup
        with patch("core.record.retention.run_retention", return_value={"conversations_scanned": 3}) as run:
            out = await cleanup._purge_records()
        run.assert_called_once()
        self.assertEqual(out, {"conversations_scanned": 3})

    def test_the_loop_names_the_pass(self):
        import inspect
        from core.tasks import cleanup
        self.assertIn("_purge_records", inspect.getsource(cleanup.workspace_cleanup_loop))


if __name__ == "__main__":
    import unittest
    unittest.main()
