# tests/test_record_legacy_conversion_unit.py
"""
TR-07 phase 3: the one-time conversion of conversations that predate the record (core/record/legacy_conversion.py).

Synthetic databases in the two old layouts that exist in the wild (the current one, and the older one that kept the provider's
call ids in `tool_calls.call_id` / `messages.tool_call_id`) are converted and compared with the old rows. What each group proves:

  * the data      user turns, tool rounds (one call, several calls, real call ids, pairing by id), added context, summaries,
                  an unanswered call, a stray tool row, an empty answer, other roles, unreadable timestamps, orphans, empties
  * the promises  non-destructive (the database file is byte for byte the same), idempotent, atomic (a failed verification or
                  a crash leaves nothing), a dry run writes nothing under the transcripts folder
  * afterwards    the converted conversation behaves like any other: paging, fetching, history for the model, continuing, editing
  * the command   exit codes, the report, `--only`, `--json`

Run with:
    pytest tests/test_record_legacy_conversion_unit.py -v
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from core.record import history, layout, legacy_conversion as lc, store, view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter

CURRENT = """
create table conversations(id text primary key, user_id text, session_id text, title text, project_id text, system_prompt text, created_at text, updated_at text);
create table messages(id text primary key, conversation_id text, role text, content text, reasoning text, type text, tool_name text, tool_args text, tool_result text, finish_reason text, chunked integer, sequence integer, created_at text);
create table tool_calls(id text primary key, message_id text, tool_name text, arguments text, created_at text);
create table conversation_summaries(id text primary key, user_id text, conversation_id text, summary_text text, last_message_id text, token_estimate integer, updated_at text);
"""
ARCHIVED = """
create table conversations(id text primary key, user_id text, session_id text, title text, project_id text, system_prompt text, created_at text, updated_at text);
create table messages(id text primary key, conversation_id text, role text, content text, reasoning text, type text, tool_name text, tool_args text, tool_result text, finish_reason text, chunked integer, tool_call_id text, sequence integer, created_at text);
create table tool_calls(id text primary key, call_id text, message_id text, tool_name text, arguments text, result text, created_at text);
create table conversation_summaries(id text primary key, user_id text, conversation_id text, summary_text text, last_message_id text, token_estimate integer, updated_at text);
"""


_OPEN: list = []


def _close_all() -> None:
    while _OPEN:
        try:
            _OPEN.pop().close()
        except Exception:
            pass


class Db:
    """A throwaway old-layout database with small helpers to fill it."""

    def __init__(self, directory: Path, schema: str = CURRENT, name: str = "old.db"):
        self.path = str(directory / name)
        self.con = sqlite3.connect(self.path)
        _OPEN.append(self.con)
        self.con.executescript(schema)
        self.archived = "call_id" in schema
        self._n = 0

    def conv(self, cid=None, user="u1", project=None):
        cid = cid or str(uuid.uuid4())
        self.con.execute("insert into conversations(id,user_id,project_id,title,created_at,updated_at) values (?,?,?,?,?,?)",
                         (cid, user, project, "t", "2026-06-01 10:00:00", "2026-06-01 10:00:00"))
        self.con.commit()
        return cid

    def msg(self, conv, role, content=None, type=None, **kw):
        self._n += 1
        mid = kw.pop("id", str(uuid.uuid4()))
        values = {"id": mid, "conversation_id": conv, "role": role, "content": content, "type": type,
                  "sequence": kw.pop("sequence", self._n), "created_at": kw.pop("created_at", f"2026-06-01 10:{self._n // 60:02d}:{self._n % 60:02d}.123456")}
        for k, v in kw.items():
            values[k] = json.dumps(v) if isinstance(v, (dict, list)) else v
        cols = ", ".join(values)
        self.con.execute(f"insert into messages({cols}) values ({', '.join('?' * len(values))})", tuple(values.values()))
        self.con.commit()
        return mid

    def call(self, message_id, name, args, call_id=None):
        self._n += 1
        if self.archived:
            self.con.execute("insert into tool_calls(id,call_id,message_id,tool_name,arguments,created_at) values (?,?,?,?,?,?)",
                             (str(uuid.uuid4()), call_id, message_id, name, json.dumps(args), f"2026-06-01 11:00:{self._n % 60:02d}"))
        else:
            self.con.execute("insert into tool_calls(id,message_id,tool_name,arguments,created_at) values (?,?,?,?,?)",
                             (str(uuid.uuid4()), message_id, name, json.dumps(args), f"2026-06-01 11:00:{self._n % 60:02d}"))
        self.con.commit()

    def summary(self, conv, text, last_message_id, user="u1"):
        self.con.execute("insert into conversation_summaries(id,user_id,conversation_id,summary_text,last_message_id,token_estimate,updated_at) values (?,?,?,?,?,?,?)",
                         (str(uuid.uuid4()), user, conv, text, last_message_id, 42, "2026-06-02 09:00:00"))
        self.con.commit()

    def tool_round(self, conv, name="read_file", args=None, result=None, call_id=None, answer=True):
        """An assistant tool-call row, its ToolCall row, its tool row. Returns (call row id, tool row id)."""
        args = args or {"path": "a.txt"}
        a = self.msg(conv, "assistant", None, "tool_call", tool_name=name, tool_args=args, **({"tool_call_id": call_id} if self.archived and call_id else {}))
        self.call(a, name, args, call_id)
        t = self.msg(conv, "tool", json.dumps(result or {"ok": True}), "tool_result", tool_name=name, tool_result=result or {"ok": True},
                     **({"tool_call_id": call_id} if self.archived and call_id else {})) if answer else None
        return a, t

    def sha(self):
        self.con.close()
        return hashlib.sha256(open(self.path, "rb").read()).hexdigest()


def _tree(root: Path):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


class _Case(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(_close_all)                       # runs first: Windows will not delete a database that is still open
        self.dir = Path(self._tmp.name)

    def convert(self, db, **kw):
        return lc.run(db.path, dry_run=kw.pop("dry_run", False), **kw)

    def rows(self, user, conv, project=None):
        return view.all_messages(StreamRef.conversation(user, conv, project))


class TestTheData(_Case):
    def test_plain_turns_keep_their_ids_order_text_and_timestamps(self):
        db = Db(self.dir)
        c = db.conv()
        ids = [db.msg(c, "user", "hello"), db.msg(c, "assistant", "hi there", "text", finish_reason="stop"),
               db.msg(c, "user", "and now?"), db.msg(c, "assistant", "later", "text")]
        report = self.convert(db)
        self.assertEqual(report.counts(), {"converted": 1})
        rows = self.rows("u1", c)
        self.assertEqual([r.id for r in rows], ids)
        self.assertEqual([(r.role, r.content) for r in rows], [("user", "hello"), ("assistant", "hi there"), ("user", "and now?"), ("assistant", "later")])
        self.assertEqual(rows[0].created_at.isoformat(), "2026-06-01T10:00:01.123456+00:00")
        self.assertEqual([r.turn for r in rows], [1, 1, 2, 2])

    def test_the_meta_file_says_it_was_converted(self):
        db = Db(self.dir)
        c = db.conv(project="p1")
        db.msg(c, "user", "x")
        self.convert(db)
        meta = store.read_meta(layout.project_conversation_folder("u1", "p1", c))
        self.assertTrue(meta["legacy"])
        self.assertEqual((meta["converted_from"], meta["project_id"], meta["source_messages"]), ("messages", "p1", 1))

    def test_a_tool_round_gets_synthetic_call_ids_and_its_result_is_paired(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "read it")
        a, t = db.tool_round(c, "read_file", {"path": "a.txt"}, {"ok": True, "result": {"content": "body"}})
        db.msg(c, "assistant", "it says body", "text")
        self.convert(db)
        rows = self.rows("u1", c)
        self.assertEqual([(r.role, r.type) for r in rows], [("user", None), ("assistant", "tool_call"), ("tool", "tool_result"), ("assistant", "text")])
        self.assertEqual(rows[1].tool_call_id, f"legacy-{a[:8]}-0")
        self.assertEqual(rows[1].tool_call_id, rows[2].tool_call_id)
        self.assertEqual((rows[1].tool_name, rows[1].tool_args), ("read_file", {"path": "a.txt"}))
        self.assertEqual(rows[2].tool_result, {"ok": True, "result": {"content": "body"}})

    def test_several_calls_in_one_round_are_paired_in_order(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "two things")
        a = db.msg(c, "assistant", None, "tool_call")
        db.call(a, "read_file", {"path": "1"})
        db.call(a, "web_search", {"q": "x"})
        db.msg(c, "tool", "{}", "tool_result", tool_name="read_file", tool_result={"ok": True, "n": 1})
        db.msg(c, "tool", "{}", "tool_result", tool_name="web_search", tool_result={"ok": True, "n": 2})
        self.convert(db)
        rows = self.rows("u1", c)
        calls = [r for r in rows if r.type == "tool_call"]
        results = [r for r in rows if r.type == "tool_result"]
        self.assertEqual([r.tool_name for r in calls], ["read_file", "web_search"])
        self.assertEqual([r.tool_call_id for r in results], [r.tool_call_id for r in calls])
        self.assertEqual([r.tool_result["n"] for r in results], [1, 2])

    def test_the_older_layout_keeps_the_providers_own_call_ids(self):
        db = Db(self.dir, ARCHIVED)
        c = db.conv()
        db.msg(c, "user", "go")
        db.tool_round(c, "shell", {"cmd": "ls"}, {"ok": True}, call_id="call_abc123")
        self.convert(db)
        rows = self.rows("u1", c)
        self.assertEqual([r.tool_call_id for r in rows if r.type in ("tool_call", "tool_result")], ["call_abc123", "call_abc123"])

    def test_results_are_paired_by_call_id_when_the_old_rows_carry_it_even_out_of_order(self):
        db = Db(self.dir, ARCHIVED)
        c = db.conv()
        db.msg(c, "user", "go")
        a = db.msg(c, "assistant", None, "tool_call")
        db.call(a, "read_file", {"path": "1"}, "call_1")
        db.call(a, "read_file", {"path": "2"}, "call_2")
        db.msg(c, "tool", "{}", "tool_result", tool_name="read_file", tool_result={"which": 2}, tool_call_id="call_2")
        db.msg(c, "tool", "{}", "tool_result", tool_name="read_file", tool_result={"which": 1}, tool_call_id="call_1")
        report = self.convert(db)
        self.assertTrue(report.ok, report.conversations[0].problems)
        pairs = {r.tool_call_id: r.tool_result["which"] for r in self.rows("u1", c) if r.type == "tool_result"}
        self.assertEqual(pairs, {"call_1": 1, "call_2": 2})

    def test_added_context_is_a_user_message_that_does_not_start_a_turn(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "[FILE ATTACHMENT] notes", "attachment_context")
        db.msg(c, "user", "what is in it?")
        self.convert(db)
        rows = self.rows("u1", c)
        self.assertEqual([(r.type, r.turn) for r in rows], [("attachment_context", 0), (None, 1)])

    def test_a_summary_becomes_a_compaction_the_history_builder_uses(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "old question")
        last = db.msg(c, "assistant", "old answer", "text")
        db.msg(c, "user", "new question")
        db.summary(c, "THE OLD SUMMARY", last)
        report = self.convert(db)
        self.assertEqual(report.conversations[0].summaries, 1)
        ref = StreamRef.conversation("u1", c)
        compaction = [r for r in view.live_records(ref) if r["kind"] == "compaction"][0]
        self.assertEqual((compaction["canon"]["covers_from_seq"], compaction["canon"]["covers_to_seq"]), (1, 2))
        import asyncio
        h = asyncio.run(history.build_history(ref=ref, user_id="u1", model_name="gpt-oss:20b", provider="groq", api_key="k"))
        self.assertEqual(h.summary, "THE OLD SUMMARY")
        self.assertEqual([m["content"] for m in h.messages], ["new question"])
        self.assertEqual(len(self.rows("u1", c)), 3, "the summary is not a message")

    def test_a_summary_whose_message_no_longer_exists_is_left_out_and_reported(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "q")
        db.summary(c, "ORPHAN SUMMARY", "a-message-that-was-deleted")
        report = self.convert(db)
        self.assertEqual(report.counts(), {"converted": 1})
        self.assertTrue(any("summary row could not be placed" in i for i in report.conversations[0].issues))
        self.assertEqual([r["kind"] for r in view.live_records(StreamRef.conversation("u1", c))], ["user"])

    def test_a_call_with_no_result_gets_an_explicit_no_result_in_the_history(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "go")
        db.tool_round(c, "shell", {"cmd": "x"}, answer=False)               # a cancelled run left the call without a result
        report = self.convert(db)
        self.assertTrue(report.ok, report.conversations[0].problems)
        import asyncio
        h = asyncio.run(history.build_history(ref=StreamRef.conversation("u1", c), user_id="u1", model_name="m", provider="groq", api_key="k"))
        self.assertIn("no result was recorded", [m for m in h.messages if m["role"] == "tool"][0]["content"])

    def test_a_tool_row_with_no_call_before_it_is_kept_and_reported(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "go")
        db.msg(c, "tool", "{}", "tool_result", tool_name="shell", tool_result={"ok": True})
        report = self.convert(db)
        self.assertEqual(report.counts(), {"converted": 1})
        self.assertTrue(any("has no call before it" in i for i in report.conversations[0].issues))
        self.assertEqual([r.role for r in self.rows("u1", c)], ["user", "tool"])

    def test_a_tool_row_with_only_text_becomes_an_output_result(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "go")
        db.tool_round(c, "shell", {"cmd": "x"}, {"ok": True})
        db.con.execute("update messages set tool_result = null, content = 'plain text output' where role = 'tool'")
        db.con.commit()
        report = self.convert(db)
        self.assertTrue(report.ok, report.conversations[0].problems)
        self.assertEqual([r.tool_result for r in self.rows("u1", c) if r.type == "tool_result"], [{"output": "plain text output"}])

    def test_an_empty_answer_stays_an_empty_answer_in_the_check_and_shows_the_placeholder(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "hi")
        db.msg(c, "assistant", "", "text")
        report = self.convert(db)
        self.assertTrue(report.ok, report.conversations[0].problems)
        self.assertEqual(self.rows("u1", c)[1].content, view.PLACEHOLDER_EMPTY_ANSWER)

    def test_other_roles_are_left_out_and_reported_without_failing_the_rest(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "system", "an old system row")
        db.msg(c, "user", "hello")
        report = self.convert(db)
        self.assertEqual(report.counts(), {"converted": 1})
        self.assertTrue(any("unsupported role" in i for i in report.conversations[0].issues))
        self.assertEqual([r.role for r in self.rows("u1", c)], ["user"])

    def test_reasoning_that_the_old_row_kept_is_kept(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "hi")
        db.msg(c, "assistant", "answer", "text", reasoning="because of X")
        self.convert(db)
        self.assertEqual(self.rows("u1", c)[1].reasoning, "because of X")

    def test_an_unreadable_timestamp_is_reported_not_fatal(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "hi", created_at="not a date")
        report = self.convert(db)
        self.assertEqual(report.counts(), {"converted": 1})
        self.assertTrue(any("timestamps could not be read" in i for i in report.conversations[0].issues))

    def test_orphans_and_empty_conversations_are_counted_not_converted(self):
        db = Db(self.dir)
        db.conv()                                                           # empty
        c = db.conv()
        db.msg(c, "user", "real")
        db.msg("no-such-conversation", "user", "an orphan")
        report = self.convert(db)
        self.assertEqual((report.empty_conversations, report.orphan_messages, report.counts()), (1, 1, {"converted": 1}))

    def test_a_database_without_the_optional_tables_still_converts(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "hi")
        db.con.execute("drop table tool_calls")
        db.con.execute("drop table conversation_summaries")
        db.con.commit()
        self.assertEqual(self.convert(db).counts(), {"converted": 1})

    def test_a_database_with_no_message_table_is_an_empty_report(self):
        path = str(self.dir / "empty.db")
        other = sqlite3.connect(path)
        _OPEN.append(other)
        other.executescript("create table other(x);")
        other.commit()
        report = lc.run(path, dry_run=True)
        self.assertEqual((report.conversations, report.ok), ([], True))

    def test_a_long_conversation_is_written_in_several_batches_and_stays_in_order(self):
        db = Db(self.dir)
        c = db.conv()
        ids = []
        for i in range(10):
            ids.append(db.msg(c, "user", f"q{i}"))
            ids.append(db.msg(c, "assistant", f"a{i}", "text"))
        with patch.object(lc, "BATCH", 3):
            report = self.convert(db)
        self.assertTrue(report.ok)
        self.assertEqual([r.id for r in self.rows("u1", c)], ids)
        self.assertEqual([r["seq"] for r in store.iter_records(layout.flat_conversation_folder("u1", c))], list(range(1, 21)))


class TestThePromises(_Case):
    def _db(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "hi")
        db.msg(c, "assistant", "hello", "text")
        return db, c

    def test_the_database_is_never_changed(self):
        db, _ = self._db()
        db.con.commit()
        before = hashlib.sha256(open(db.path, "rb").read()).hexdigest()
        lc.run(db.path, dry_run=False)
        lc.run(db.path, dry_run=True)
        self.assertEqual(hashlib.sha256(open(db.path, "rb").read()).hexdigest(), before)

    def test_the_database_is_opened_read_only(self):
        db, _ = self._db()
        db.con.commit()
        seen = {}
        real = sqlite3.connect

        def spy(target, *a, **kw):
            seen["target"] = target
            return real(target, *a, **kw)

        with patch.object(lc.sqlite3, "connect", spy):
            lc.run(db.path, dry_run=True)
        self.assertIn("mode=ro", seen["target"])

    def test_a_second_run_changes_nothing(self):
        db, c = self._db()
        lc.run(db.path, dry_run=False)
        folder = layout.flat_conversation_folder("u1", c)
        files = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}
        again = lc.run(db.path, dry_run=False)
        self.assertEqual(again.counts(), {"already_converted": 1})
        self.assertEqual({p: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}, files)

    def test_a_conversation_that_already_has_a_record_is_never_overwritten(self):
        db, c = self._db()
        import asyncio
        asyncio.run(RecordWriter.for_conversation("u1", c).user_message("written by the new code"))
        report = lc.run(db.path, dry_run=False)
        self.assertEqual(report.counts(), {"already_converted": 1})
        self.assertEqual([r.content for r in self.rows("u1", c)], ["written by the new code"])

    def test_a_dry_run_writes_nothing_under_the_transcripts_folder(self):
        db, c = self._db()
        report = lc.run(db.path, dry_run=True)
        self.assertEqual(report.counts(), {"converted": 1})
        self.assertEqual(report.conversations[0].records, 2)
        self.assertEqual(_tree(layout.root()), [])

    def test_a_dry_run_still_verifies(self):
        db, _ = self._db()
        with patch.object(lc, "verify", return_value=["forced difference"]):
            report = lc.run(db.path, dry_run=True)
        self.assertEqual((report.counts(), report.ok), ({"failed": 1}, False))

    def test_a_failed_verification_writes_nothing_and_the_others_still_convert(self):
        db, good = self._db()
        bad = db.conv()
        db.msg(bad, "user", "this one will not verify")
        real = lc.verify
        with patch.object(lc, "verify", side_effect=lambda folder, cid, *a, **kw: ["forced difference"] if cid == bad else real(folder, cid, *a, **kw)):
            report = lc.run(db.path, dry_run=False)
        self.assertEqual(report.counts(), {"converted": 1, "failed": 1})
        self.assertFalse(report.ok)
        self.assertFalse(layout.flat_conversation_folder("u1", bad).exists())
        self.assertEqual([p for p in layout.root().rglob(".converting-*")], [], "no staging folder is left behind")
        self.assertTrue(layout.flat_conversation_folder("u1", good).exists())

    def test_an_error_while_writing_is_a_failure_for_that_conversation_only(self):
        db, c = self._db()
        with patch.object(store.SegmentLog, "append", side_effect=OSError("disk full")):
            report = lc.run(db.path, dry_run=False)
        self.assertEqual(report.counts(), {"failed": 1})
        self.assertIn("disk full", report.conversations[0].problems[0])
        self.assertFalse(layout.flat_conversation_folder("u1", c).exists())

    def test_a_leftover_staging_folder_from_a_crash_is_replaced(self):
        db, c = self._db()
        final = layout.flat_conversation_folder("u1", c)
        stage = final.parent / (".converting-" + final.name)
        # what an interrupted run could leave: a segment with a record of an earlier attempt in it
        store.get_log(stage).append([{"kind": "user", "id": "stale-record", "canon": {"content": "STALE LEFTOVER"}}])
        store.close_folder(stage)
        report = lc.run(db.path, dry_run=False)
        self.assertEqual(report.counts(), {"converted": 1})
        self.assertFalse(stage.exists())
        self.assertEqual([r.content for r in self.rows("u1", c)], ["hi", "hello"], "nothing of the leftover is in the result")

    def test_a_leftover_staging_folder_is_not_taken_for_a_converted_conversation(self):
        db, c = self._db()
        final = layout.flat_conversation_folder("u1", c)
        (final.parent / (".converting-" + final.name)).mkdir(parents=True)
        self.assertEqual(lc.run(db.path, dry_run=True).counts(), {"converted": 1})

    def _with_builder(self, change):
        """Run the conversion with a builder that damages what it builds, to prove the check notices."""
        real = lc.build_records

        def damaged(*a, **kw):
            records, issues = real(*a, **kw)
            return change(records), issues

        return patch.object(lc, "build_records", damaged)

    def _tool_db(self, name="old.db"):
        db = Db(self.dir, name=name)
        c = db.conv()
        db.msg(c, "user", "go")
        db.tool_round(c, "read_file", {"path": "a"}, {"ok": True, "result": "body"})
        db.msg(c, "assistant", "done", "text")
        return db, c

    def test_verification_notices_a_lost_message(self):
        db, c = self._tool_db()
        with self._with_builder(lambda recs: recs[:-1]):
            report = lc.run(db.path, dry_run=False)
        self.assertEqual(report.counts(), {"failed": 1})
        self.assertIn("messages expected", report.conversations[0].problems[0])
        self.assertFalse(layout.flat_conversation_folder("u1", c).exists())

    def test_verification_notices_a_changed_tool_result(self):
        db, c = self._tool_db()

        def change(recs):
            for r in recs:
                if r["kind"] == "tool_result":
                    r["canon"]["result"] = {"ok": True, "result": "SOMETHING ELSE"}
            return recs

        with self._with_builder(change):
            report = lc.run(db.path, dry_run=True)
        self.assertEqual(report.counts(), {"failed": 1})
        self.assertTrue(any("tool result differs" in p for p in report.conversations[0].problems), report.conversations[0].problems)

    def test_verification_notices_changed_text_a_changed_id_and_a_changed_tool_name(self):
        cases = [
            ("user text", lambda recs: [{**r, "canon": {**r["canon"], "content": "TAMPERED"}} if r["kind"] == "user" else r for r in recs], "user text differs"),
            ("answer text", lambda recs: [{**r, "canon": {**r["canon"], "content": "TAMPERED"}} if r["kind"] == "model_call" and not r["canon"].get("tool_calls") else r for r in recs], "answer text differs"),
            ("id", lambda recs: [{**r, "id": "other-id"} if r["kind"] == "user" else r for r in recs], "id differs"),
            ("tool name", lambda recs: [{**r, "canon": {**r["canon"], "tool_name": "shell"}} if r["kind"] == "tool_result" else r for r in recs], "tool name differs"),
        ]
        for what, change, expected in cases:
            with self.subTest(what):
                db, c = self._tool_db(name=what.replace(" ", "_") + ".db")
                with self._with_builder(change):
                    report = lc.run(db.path, dry_run=True)
                self.assertTrue(any(expected in p for p in report.conversations[0].problems), (what, report.conversations[0].problems))
                db.con.close()

    def test_only_one_conversation_can_be_asked_for(self):
        db, a = self._db()
        b = db.conv()
        db.msg(b, "user", "other")
        report = lc.run(db.path, dry_run=False, only=b)
        self.assertEqual([c.conversation_id for c in report.conversations], [b])
        self.assertFalse(layout.flat_conversation_folder("u1", a).exists())


class TestAfterwards(_Case):
    def test_a_converted_conversation_pages_fetches_and_builds_history_like_any_other(self):
        import asyncio
        db = Db(self.dir)
        c = db.conv()
        for i in range(3):
            db.msg(c, "user", f"q{i}")
            db.tool_round(c, "read_file", {"path": f"{i}.txt"}, {"ok": True, "result": f"body {i}"})
            db.msg(c, "assistant", f"a{i}", "text")
        lc.run(db.path, dry_run=False)
        ref = StreamRef.conversation("u1", c)
        rows = view.all_messages(ref)
        seen, cursor = [], None
        for _ in range(20):
            page, more, cursor = view.list_messages(ref, limit=3, before_id=cursor)
            seen = [r.id for r in page] + seen
            if not more:
                break
        self.assertEqual(seen, [r.id for r in rows])
        self.assertTrue(all(view.get_message(ref, r.id) for r in rows))
        h = asyncio.run(history.build_history(ref=ref, user_id="u1", model_name="m", provider="groq", api_key="k"))
        calls = [c_["id"] for m in h.messages for c_ in (m.get("tool_calls") or [])]
        self.assertEqual(len(calls), 3)
        self.assertEqual([m["tool_call_id"] for m in h.messages if m["role"] == "tool"], calls)
        self.assertIn("body 1", json.dumps(h.messages))

    def test_a_converted_conversation_can_be_continued_and_edited(self):
        import asyncio
        db = Db(self.dir)
        c = db.conv()
        first = db.msg(c, "user", "first")
        db.msg(c, "assistant", "answer", "text")
        second = db.msg(c, "user", "second")
        db.msg(c, "assistant", "answer 2", "text")
        lc.run(db.path, dry_run=False)
        ref = StreamRef.conversation("u1", c)
        w = RecordWriter.for_conversation("u1", c)
        asyncio.run(w.user_message("after the conversion"))
        self.assertEqual([r["seq"] for r in w.records()], [1, 2, 3, 4, 5], "the sequence continues where the old rows ended")
        self.assertEqual(asyncio.run(view.truncate_from(ref, second)), 3)
        self.assertEqual([r.content for r in view.all_messages(ref)], ["first", "answer"])


class TestTheCommand(_Case):
    def _db(self):
        db = Db(self.dir)
        c = db.conv()
        db.msg(c, "user", "hi")
        db.msg(c, "assistant", "hello", "text")
        return db, c

    def _main(self, *args):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            code = lc.main(list(args))
        return code, out.getvalue()

    def test_a_dry_run_exits_zero_and_says_so(self):
        db, _ = self._db()
        code, out = self._main("--db", db.path, "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN", out)
        self.assertIn("every conversation verified", out)
        self.assertEqual(_tree(layout.root()), [])

    def test_a_failure_exits_one_and_names_the_problem(self):
        db, _ = self._db()
        with patch.object(lc, "verify", return_value=["forced difference"]):
            code, out = self._main("--db", db.path, "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("PROBLEM: forced difference", out)
        self.assertIn("DID NOT VERIFY", out)

    def test_the_report_can_be_written_as_json(self):
        db, c = self._db()
        target = self.dir / "report.json"
        code, _ = self._main("--db", db.path, "--dry-run", "--json", str(target))
        report = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual((code, report["ok"], report["counts"], report["conversations"][0]["conversation_id"]), (0, True, {"converted": 1}, c))

    def test_the_transcripts_folder_can_be_chosen(self):
        db, c = self._db()
        elsewhere = self.dir / "elsewhere"
        original = layout.TRANSCRIPTS_DIR
        try:
            code, _ = self._main("--db", db.path, "--transcripts-dir", str(elsewhere))
        finally:
            layout.TRANSCRIPTS_DIR = original
        self.assertEqual(code, 0)
        self.assertTrue((elsewhere / "u1" / "conversations" / c / "0001.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
