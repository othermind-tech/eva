# tests/test_record_store_unit.py
"""
TR-07 phase 1: the files of the conversation record (core/record/store.py, layout.py, recorder.py).

No network, no model, no database: these are the append-only JSONL segments, the folder layout, blobs, masking, the
torn-line repair and the writer's own rules. The hooks that feed the record are in test_record_hooks_unit.py.

Run with:
    pytest tests/test_record_store_unit.py -v
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from types import SimpleNamespace

import pytest

from config import settings
from core.record import layout, store
from core.record.recorder import RecordWriteError, RecordWriter
from core.security import known_secrets


def _rec(kind="user", **canon):
    return {"kind": kind, "canon": canon or {"content": "x"}}


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "log"


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# --------------------------------------------------------------------------------------------------------
# segments
# --------------------------------------------------------------------------------------------------------

def test_first_write_creates_a_segment_with_a_header(folder):
    stored = store.get_log(folder).append([_rec(content="hello")])
    assert [r["seq"] for r in stored] == [1]
    lines = _lines(folder / "0001.jsonl")
    assert lines[0]["header"] is True and lines[0]["segment"] == 1 and lines[0]["first_seq"] == 1
    assert lines[1]["kind"] == "user" and lines[1]["canon"] == {"content": "hello"}
    assert lines[1]["id"] and lines[1]["ts"]


def test_sequence_numbers_run_across_batches_and_across_a_restart(folder):
    log = store.get_log(folder)
    log.append([_rec(), _rec("model_call")])
    log.append([_rec("tool_result")])
    store.reset_for_tests()                         # a new process
    stored = store.get_log(folder).append([_rec()])
    assert stored[0]["seq"] == 4
    assert [r["seq"] for r in store.iter_records(folder)] == [1, 2, 3, 4]


def test_a_segment_rolls_over_at_the_record_limit_and_a_batch_is_never_split(folder, monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIPT_SEGMENT_MAX_RECORDS", 3)
    log = store.get_log(folder)
    log.append([_rec(), _rec()])
    log.append([_rec(), _rec(), _rec()])            # does not fit next to the first two: starts segment 2
    names = [p.name for p in store.segment_files(folder)]
    assert names == ["0001.jsonl", "0002.jsonl"]
    first = [r["seq"] for r in store.iter_records(folder) if r["seq"] <= 2]
    assert first == [1, 2]
    second_header = _lines(folder / "0002.jsonl")[0]
    assert second_header["first_seq"] == 3
    assert [r["seq"] for r in store.iter_records(folder)] == [1, 2, 3, 4, 5]


def test_a_segment_rolls_over_at_the_size_limit(folder, monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIPT_SEGMENT_MAX_BYTES", 600)
    log = store.get_log(folder)
    for _ in range(6):
        log.append([_rec(content="y" * 200)])
    assert len(store.segment_files(folder)) >= 3
    assert [r["seq"] for r in store.iter_records(folder)] == [1, 2, 3, 4, 5, 6]


def test_a_batch_bigger_than_a_segment_still_gets_one_segment_of_its_own(folder, monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIPT_SEGMENT_MAX_BYTES", 300)
    log = store.get_log(folder)
    log.append([_rec(content="a")])
    log.append([_rec(content="b" * 400), _rec(content="c" * 400)])
    assert [r["seq"] for r in store.iter_records(folder)] == [1, 2, 3]
    assert len(store.segment_files(folder)) == 2


def test_the_record_count_survives_a_restart_when_deciding_to_roll_over(folder, monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIPT_SEGMENT_MAX_RECORDS", 4)
    store.get_log(folder).append([_rec(), _rec(), _rec()])
    store.reset_for_tests()
    store.get_log(folder).append([_rec(), _rec()])      # 3 + 2 > 4: new segment
    assert len(store.segment_files(folder)) == 2


def test_turns_count_user_records_and_continue_across_segments_and_restarts(folder, monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIPT_SEGMENT_MAX_RECORDS", 2)
    log = store.get_log(folder)
    log.append([_rec("user")])                       # turn 1
    log.append([_rec("model_call")])
    log.append([_rec("user")])                       # turn 2 (new segment)
    log.append([_rec("tool_result")])
    store.reset_for_tests()
    stored = store.get_log(folder).append([_rec("user")])
    assert stored[0]["turn"] == 3
    turns = {(r["kind"], r["seq"]): r["turn"] for r in store.iter_records(folder)}
    assert turns[("model_call", 2)] == 1 and turns[("tool_result", 4)] == 2


def test_added_context_does_not_start_a_turn(folder):
    log = store.get_log(folder)
    log.append([_rec("user")])
    stored = log.append([{"kind": "user", "subtype": "attachment_context", "canon": {"content": "ctx"}}])
    assert stored[0]["turn"] == 1
    store.reset_for_tests()
    assert store.get_log(folder).append([_rec("user")])[0]["turn"] == 2


def test_an_empty_batch_writes_nothing(folder):
    assert store.get_log(folder).append([]) == []
    assert not folder.exists()


# --------------------------------------------------------------------------------------------------------
# crash safety
# --------------------------------------------------------------------------------------------------------

def test_a_torn_last_line_is_cut_off_when_the_folder_is_opened_again(folder):
    store.get_log(folder).append([_rec(content="one"), _rec(content="two")])
    path = folder / "0001.jsonl"
    with open(path, "ab") as handle:
        handle.write(b'{"seq":3,"kind":"user","canon":{"content":"tor')       # the process died mid-write
    store.reset_for_tests()
    assert [r["seq"] for r in store.iter_records(folder)] == [1, 2], "the reader skips a torn line"
    stored = store.get_log(folder).append([_rec(content="three")])
    assert stored[0]["seq"] == 3
    assert [r["canon"]["content"] for r in store.iter_records(folder)] == ["one", "two", "three"]
    assert path.read_bytes().endswith(b"\n")


def test_a_garbage_line_in_the_middle_is_skipped_not_fatal(folder):
    store.get_log(folder).append([_rec(content="one")])
    with open(folder / "0001.jsonl", "ab") as handle:
        handle.write(b"this is not json\n")
    store.reset_for_tests()
    store.get_log(folder).append([_rec(content="two")])
    assert [r["canon"]["content"] for r in store.iter_records(folder)] == ["one", "two"]


def test_a_second_writer_that_appended_never_makes_the_first_repeat_a_sequence_number(folder):
    first = store.SegmentLog(folder)
    first.append([_rec(content="one")])
    second = store.SegmentLog(folder)                 # another process, a repair tool: appends behind the first one's back
    second.append([_rec(content="two"), _rec(content="three")])
    stored = first.append([_rec(content="four")])
    assert stored[0]["seq"] == 4
    assert [r["seq"] for r in store.iter_records(folder)] == [1, 2, 3, 4]
    assert [r["turn"] for r in store.iter_records(folder)] == [1, 2, 3, 4]


def test_a_writer_that_thought_the_folder_was_empty_notices_files_that_appeared(folder):
    first = store.SegmentLog(folder)
    assert first.next_seq == 1                        # opened, nothing written yet
    store.SegmentLog(folder).append([_rec(content="elsewhere")])
    assert first.append([_rec(content="here")])[0]["seq"] == 2


def test_the_writer_notices_when_its_folder_was_removed(folder):
    log = store.get_log(folder)
    log.append([_rec(), _rec()])
    import shutil
    shutil.rmtree(folder)
    stored = log.append([_rec()])                    # same in-memory log object
    assert stored[0]["seq"] == 1
    assert (folder / "0001.jsonl").exists()


def test_nothing_is_held_open_so_the_folder_can_be_deleted_at_once(folder):
    import shutil
    store.get_log(folder).append([_rec()])
    shutil.rmtree(folder)                            # raises on Windows if a handle were still open
    assert not folder.exists()


# --------------------------------------------------------------------------------------------------------
# blobs and masking
# --------------------------------------------------------------------------------------------------------

def test_a_large_field_is_stored_once_by_hash_and_comes_back_when_resolved(folder, monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIPT_BLOB_THRESHOLD_BYTES", 200)
    big = {"output": "z" * 1000}
    log = store.get_log(folder)
    log.append([{"kind": "tool_result", "canon": big}, {"kind": "tool_result", "canon": big}])
    raw = list(store.iter_records(folder))
    assert "canon" not in raw[0] and raw[0]["canon_ref"]["size"] > 200
    assert raw[0]["canon_ref"] == raw[1]["canon_ref"], "identical values share one blob"
    blobs = [p for p in (folder / "blobs").rglob("*") if p.is_file()]
    assert len(blobs) == 1
    assert [r["canon"] for r in store.iter_records(folder, resolve=True)] == [big, big]
    assert "canon_ref" not in store.iter_records(folder, resolve=True).__next__()


def test_a_small_field_stays_in_the_line(folder):
    store.get_log(folder).append([_rec(content="small")])
    rec = next(store.iter_records(folder))
    assert rec["canon"] == {"content": "small"} and "canon_ref" not in rec
    assert not (folder / "blobs").exists()


def test_a_missing_blob_resolves_to_none_instead_of_failing(folder, monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIPT_BLOB_THRESHOLD_BYTES", 50)
    store.get_log(folder).append([{"kind": "tool_result", "canon": {"output": "q" * 500}}])
    for p in (folder / "blobs").rglob("*"):
        if p.is_file():
            p.unlink()
    assert next(store.iter_records(folder, resolve=True)).get("canon") is None


def test_managed_credentials_are_masked_before_they_are_written(folder):
    known_secrets.reset_for_tests()
    known_secrets.register("provider:groq", "gsk_live_0123456789abcdef")
    try:
        store.get_log(folder).append([_rec(content="my key is gsk_live_0123456789abcdef ok")])
    finally:
        known_secrets.reset_for_tests()
    text = (folder / "0001.jsonl").read_text(encoding="utf-8")
    assert "gsk_live_0123456789abcdef" not in text
    assert "REDACTED:provider:groq" in text


def test_unicode_and_lone_surrogates_do_not_break_a_write(folder):
    store.get_log(folder).append([_rec(content="héllo 日本語 \ud83d broken")])
    rec = next(store.iter_records(folder))
    assert "日本語" in rec["canon"]["content"]


def test_concurrent_writers_never_duplicate_or_skip_a_sequence_number(folder):
    log = store.get_log(folder)

    def work():
        for _ in range(25):
            log.append([_rec(), _rec()])

    threads = [threading.Thread(target=work) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    seqs = [r["seq"] for r in store.iter_records(folder)]
    assert seqs == list(range(1, 301))


def test_the_meta_file_is_written_once(folder):
    store.write_meta(folder, {"schema": 1, "user_id": "u"})
    assert store.read_meta(folder) == {"schema": 1, "user_id": "u"}
    assert store.read_meta(folder / "nope") is None


# --------------------------------------------------------------------------------------------------------
# layout
# --------------------------------------------------------------------------------------------------------

def test_a_conversation_without_a_project_lives_in_the_flat_folder():
    folder = layout.conversation_folder("u1", "c1")
    assert folder == layout.root() / "u1" / "conversations" / "c1"


def test_a_project_conversation_lives_under_its_project():
    folder = layout.conversation_folder("u1", "c1", "p1")
    assert folder == layout.root() / "u1" / "projects" / "p1" / "conversations" / "c1"


def test_a_daemon_run_has_a_folder_of_its_own():
    assert layout.daemon_run_folder("u1", "d1", "r1") == layout.root() / "u1" / "daemons" / "d1" / "runs" / "r1"


def test_path_components_cannot_escape_the_root():
    for evil in ("../../etc", "..", ".", "", "a/b", "a\\b", "c:\\x"):
        folder = layout.conversation_folder("u1", evil)
        assert layout.root() in folder.parents, evil
        assert ".." not in folder.relative_to(layout.root()).parts


def test_a_conversation_found_without_a_project_is_found_in_its_project_folder():
    proj = layout.project_conversation_folder("u1", "p1", "c1")
    proj.mkdir(parents=True)
    layout.forget_cache_for_tests()
    assert layout.conversation_folder("u1", "c1") == proj


def test_linking_to_a_project_moves_the_whole_folder_with_its_segments_and_blobs():
    writer = RecordWriter.for_conversation("u1", "c1")
    log = store.get_log(writer.folder)
    log.append([_rec(content="before")])
    flat = layout.flat_conversation_folder("u1", "c1")
    assert flat.is_dir()
    moved = layout.move_conversation_to_project("u1", "c1", "p1")
    assert moved == layout.project_conversation_folder("u1", "p1", "c1")
    assert not flat.exists() and (moved / "0001.jsonl").exists()
    # a later write goes to the new place, continuing the sequence
    stored = RecordWriter.for_conversation("u1", "c1", "p1").folder
    assert stored == moved
    assert store.get_log(moved).append([_rec(content="after")])[0]["seq"] == 2


def test_a_write_that_learns_of_the_project_late_moves_the_flat_folder():
    store.get_log(layout.conversation_folder("u1", "c1")).append([_rec()])
    folder = layout.conversation_folder("u1", "c1", "p1")
    assert folder == layout.project_conversation_folder("u1", "p1", "c1")
    assert (folder / "0001.jsonl").exists()
    assert not layout.flat_conversation_folder("u1", "c1").exists()


def test_moving_a_conversation_with_no_record_is_a_no_op():
    assert layout.move_conversation_to_project("u1", "ghost", "p1") is None


def test_deleting_a_conversation_removes_its_record_wherever_it_is():
    store.get_log(layout.conversation_folder("u1", "flat")).append([_rec()])
    store.get_log(layout.conversation_folder("u1", "inproj", "p1")).append([_rec()])
    assert layout.delete_conversation("u1", "flat")
    assert layout.delete_conversation("u1", "inproj")
    assert not layout.flat_conversation_folder("u1", "flat").exists()
    assert not layout.project_conversation_folder("u1", "p1", "inproj").exists()
    assert layout.delete_conversation("u1", "never-existed") is False


def test_deleting_all_conversations_of_a_user_keeps_other_users_and_daemon_runs():
    store.get_log(layout.conversation_folder("u1", "a")).append([_rec()])
    store.get_log(layout.conversation_folder("u1", "b", "p1")).append([_rec()])
    store.get_log(layout.conversation_folder("u2", "a")).append([_rec()])
    store.get_log(layout.daemon_run_folder("u1", "d", "r")).append([_rec()])
    layout.delete_all_conversations("u1")
    assert not layout.flat_conversation_folder("u1", "a").exists()
    assert not layout.project_conversation_folder("u1", "p1", "b").exists()
    assert layout.flat_conversation_folder("u2", "a").exists()
    assert layout.daemon_run_folder("u1", "d", "r").exists()


# --------------------------------------------------------------------------------------------------------
# the writer
# --------------------------------------------------------------------------------------------------------

class TestRecordWriter(unittest.IsolatedAsyncioTestCase):
    async def test_a_user_message_is_recorded_and_its_record_id_is_the_message_id(self):
        w = RecordWriter.for_conversation("u1", "c1", execution_id="e1")
        message_id = await w.user_message("hi there")
        rec = w.records()[0]
        assert (rec["kind"], rec["id"], rec["turn"], rec["execution_id"]) == ("user", message_id, 1, "e1")
        assert rec["canon"] == {"content": "hi there"}
        assert "external_id" not in rec
        meta = store.read_meta(w.folder)
        assert meta["user_id"] == "u1" and meta["conversation_id"] == "c1" and meta["legacy"] is False

    async def test_a_model_call_keeps_reasoning_wire_and_usage_and_returns_its_id(self):
        w = RecordWriter.for_conversation("u1", "c1")
        call_id = await w.model_call({
            "step": 0, "provider": "groq", "model": "m", "text": "narration", "reasoning": "thoughts",
            "tool_calls": [{"id": "t1", "name": "read_file", "arguments": {"path": "a"}}],
            "wire": {"role": "assistant", "x": 1}, "usage": {"prompt_tokens": 5},
        })
        rec = w.records()[0]
        assert rec["id"] == call_id and rec["wire"] == {"role": "assistant", "x": 1}
        assert rec["canon"]["reasoning"] == "thoughts" and rec["canon"]["finish"] == "tool_calls"
        assert rec["canon"]["tool_calls"] == [{"id": "t1", "name": "read_file", "arguments": {"path": "a"}}]
        assert (rec["provider"], rec["model"], rec["step"]) == ("groq", "m", 0)

    async def test_the_first_model_call_that_used_tools_is_remembered_for_the_cancel_rollback(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.model_call({"text": "no tools here"})
        assert w.first_tool_round_id is None
        first = await w.model_call({"text": "", "tool_calls": [{"id": "a", "name": "t", "arguments": {}}]})
        await w.model_call({"text": "", "tool_calls": [{"id": "b", "name": "t", "arguments": {}}]})
        assert w.first_tool_round_id == first

    async def test_a_lane_writes_its_own_folder_and_sequence(self):
        parent = RecordWriter.for_conversation("u1", "c1")
        await parent.user_message("go")
        lane = parent.lane_writer("agent-1")
        assert await lane.model_call({"text": "sub answer", "provider": "p", "model": "m"})
        assert lane.folder == parent.folder / "lanes" / "agent-1"
        assert lane.records()[0]["canon"]["content"] == "sub answer" and lane.records()[0]["seq"] == 1
        assert [r["seq"] for r in parent.records()] == [1], "the parent's own sequence is not touched"

    async def test_a_daemon_run_records_in_its_own_folder(self):
        w = RecordWriter.for_daemon_run("u1", "d1", "run1")
        await w.user_message("go", subtype="daemon_trigger")
        assert w.folder == layout.daemon_run_folder("u1", "d1", "run1")
        assert store.read_meta(w.folder)["kind"] == "daemon_run"

    async def test_a_background_call_is_tagged_and_remembered_by_purpose(self):
        w = RecordWriter.for_conversation("u1", "c1")
        rid = await w.background_call(purpose="TitleGenerator", provider="p", model="m", text="A title", input_chars=40)
        rec = w.records()[0]
        assert rec["kind"] == "model_call" and rec["purpose"] == "TitleGenerator" and rec["id"] == rid
        assert w.background_call_ids["TitleGenerator"] == rid
        assert rec["canon"] == {"content": "A title", "input_chars": 40}

    async def test_a_failed_background_call_keeps_the_error(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.background_call(purpose="X", provider="p", model="m", text=None, error="boom")
        assert w.records()[0]["canon"]["error"] == "boom"

    async def test_a_compaction_names_what_it_covers_and_is_synced(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("first")
        comp = await w.compaction(summary_text="they said things", covers_from_seq=1, covers_to_seq=1, model_call_id="mc1")
        rec = [r for r in w.records() if r["kind"] == "compaction"][0]
        assert rec["id"] == comp
        assert (rec["canon"]["covers_from_seq"], rec["canon"]["covers_to_seq"]) == (1, 1)
        assert rec["canon"]["model_call_id"] == "mc1" and rec["canon"]["summary"] == "they said things"

    async def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            await RecordWriter.for_conversation("u1", "c1").event("bogus", {})

    async def test_a_failing_disk_fails_the_transcript_writes_loudly(self):
        from unittest.mock import patch
        w = RecordWriter.for_conversation("u1", "c1")
        with patch.object(store.SegmentLog, "append", side_effect=OSError("disk full")):
            with self.assertLogs("core.record.recorder", level="ERROR"):
                with self.assertRaises(RecordWriteError):
                    await w.user_message("hello")
                with self.assertRaises(RecordWriteError):
                    await w.model_call({"text": "x"})
                with self.assertRaises(RecordWriteError):
                    await w.tool_results([], [(SimpleNamespace(call_id="a", tool_name="t", arguments={}), {"ok": True})])
                with self.assertRaises(RecordWriteError):
                    await w.revert(from_seq=1, to_seq=2, reason="x")

    async def test_a_failing_disk_does_not_fail_an_audit_only_record(self):
        from unittest.mock import patch
        w = RecordWriter.for_conversation("u1", "c1")
        with patch.object(store.SegmentLog, "append", side_effect=OSError("disk full")):
            with self.assertLogs("core.record.recorder", level="ERROR"):
                assert await w.event("gate", {"gate": "tool_approval"}) is None
                assert await w.background_call(purpose="x", provider="p", model="m", text="t") is None

    async def test_tool_results_return_one_id_per_call_in_order(self):
        w = RecordWriter.for_conversation("u1", "c1")
        tc1 = SimpleNamespace(call_id="a", tool_name="read_file", arguments={"path": "x"})
        tc2 = SimpleNamespace(call_id="b", tool_name="web_search", arguments={"q": "y"})
        ids = await w.tool_results([tc1, tc2], [(tc1, {"content": "body"}), (tc2, "plain text")])
        recs = w.records()
        assert ids == [r["id"] for r in recs]
        assert [r["kind"] for r in recs] == ["tool_result", "tool_result"]
        assert recs[1]["canon"]["result"] == {"output": "plain text"}

    async def test_a_revert_names_the_range_it_supersedes(self):
        w = RecordWriter.for_conversation("u1", "c1")
        await w.user_message("x")
        rid = await w.revert(from_seq=1, to_seq=1, reason="edit", from_record_id="abc")
        rec = [r for r in w.records() if r["id"] == rid][0]
        assert rec["kind"] == "revert" and rec["canon"] == {"supersedes": [1, 1], "reason": "edit", "from_record_id": "abc"}


if __name__ == "__main__":
    unittest.main()
