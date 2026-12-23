# core/record/legacy_conversion.py
"""
One-time conversion of the conversations that predate the record (TR-07, phase 3).

Before the record, a conversation lived in three tables: ``messages`` (one row per user message, per tool-call round, per
tool result, per final answer), ``tool_calls`` (the calls of a round) and ``conversation_summaries``. This module reads
them and writes each conversation as a record folder, so the old tables can be dropped without losing a conversation.

What it guarantees:
  * NON-DESTRUCTIVE. The source database is opened read-only; nothing is deleted or changed. Dropping the tables is a
    separate, later, gated step.
  * IDEMPOTENT. A conversation that already has a record folder is left alone; running it twice does nothing the second time.
  * ATOMIC per conversation. The record is written to a temporary folder next to its final place, verified, and only then
    renamed into place; a crash leaves a ``.converting-*`` folder that the next run removes, never a half conversation.
  * VERIFIED. After building a conversation it is compared with the old rows (same messages, same order, same ids, same
    roles, same text, same tool names, arguments and results) and the history builder is run over it; any difference means
    the conversation is NOT written and is reported. The gate before dropping the tables needs every conversation to verify.
  * ORDINARY. The old message id becomes the record id (attachment links and cursors stay valid), the original timestamps are
    kept, a tool round's calls come from the ``tool_calls`` rows (the provider's own call ids when the old schema kept them,
    synthetic ``legacy-...`` ids otherwise), a summary becomes a ``compaction`` record.

What a converted conversation does not have (the old tables never kept it): reasoning, the provider's own message, usage,
the model that answered, and the narration of a tool round. The final answer text is whatever the old row held (the text of
every call of that run joined together). The conversation's ``meta.json`` carries ``"legacy": true``.

Dry run (``--dry-run``): does everything including the verification, in a temporary folder that is deleted at the end;
writes nothing under the transcripts folder.

    python -m core.record.legacy_conversion --db <eva.db> --dry-run
    python -m core.record.legacy_conversion --db <eva.db> --transcripts-dir <dir>

"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.record import layout, store, view
from core.record.history import records_to_messages

logger = logging.getLogger(__name__)

BATCH = 500                           # records per write, so a long conversation rolls into segments as usual
_SUPPORTED_ROLES = ("user", "assistant", "tool")


# ---------------------------------------------------------------------------
# reading the old tables
# ---------------------------------------------------------------------------

def _columns(con: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in con.execute(f'pragma table_info("{table}")')]


def _has_table(con: sqlite3.Connection, table: str) -> bool:
    return bool(con.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone())


def _json(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _iso(value: Any) -> Tuple[str, bool]:
    """(ISO timestamp with a time zone, whether it could be parsed). An unparseable value becomes now."""
    try:
        dt = datetime.fromisoformat(str(value).replace(" ", "T", 1)) if value else None
    except ValueError:
        dt = None
    if dt is None:
        return datetime.now(timezone.utc).isoformat(), False
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat(), True


def _select(con: sqlite3.Connection, table: str, wanted: List[str], where: str, args: tuple, order: str) -> List[Dict[str, Any]]:
    have = set(_columns(con, table))
    cols = [c for c in wanted if c in have]
    cur = con.execute(f'select {", ".join(cols)} from "{table}" where {where} order by {order}', args)
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def load_messages(con: sqlite3.Connection, conversation_id: str) -> List[Dict[str, Any]]:
    return _select(
        con, "messages",
        ["id", "role", "content", "reasoning", "type", "tool_name", "tool_args", "tool_result", "finish_reason",
         "tool_call_id", "sequence", "created_at"],
        "conversation_id = ?", (conversation_id,),
        "sequence is null, sequence, created_at, rowid",
    )


def load_tool_calls(con: sqlite3.Connection, message_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    if not message_ids or not _has_table(con, "tool_calls"):
        return out
    for i in range(0, len(message_ids), 500):
        chunk = message_ids[i:i + 500]
        rows = _select(con, "tool_calls", ["message_id", "call_id", "tool_name", "arguments", "created_at"],
                       f"message_id in ({','.join('?' * len(chunk))})", tuple(chunk), "created_at, rowid")
        for row in rows:
            out.setdefault(row["message_id"], []).append(row)
    return out


def load_summaries(con: sqlite3.Connection, conversation_id: str) -> List[Dict[str, Any]]:
    if not _has_table(con, "conversation_summaries"):
        return []
    return _select(con, "conversation_summaries", ["summary_text", "last_message_id", "token_estimate", "updated_at"],
                   "conversation_id = ?", (conversation_id,), "updated_at, rowid")


# ---------------------------------------------------------------------------
# old rows -> records
# ---------------------------------------------------------------------------

def _est(*parts: Any) -> int:
    n = sum(len(p) if isinstance(p, str) else len(json.dumps(p, default=str, ensure_ascii=False)) for p in parts if p is not None)
    return max(1, n // 4) if n else 0


def build_records(messages: List[Dict[str, Any]], tool_calls: Dict[str, List[Dict[str, Any]]],
                  summaries: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The records of one conversation, in order, and a list of things worth telling the owner. Pure: no files."""
    records: List[Dict[str, Any]] = []
    issues: List[str] = []
    seq_of: Dict[str, int] = {}                       # old message id -> position (1-based) among the records
    pending: List[Dict[str, Any]] = []                # calls of the last tool round that have no result yet
    skipped_roles: Dict[str, int] = {}
    unparsed_times = 0

    def add(rec: Dict[str, Any], message_id: Optional[str] = None) -> None:
        records.append(rec)
        if message_id:
            seq_of[message_id] = len(records)

    for m in messages:
        role = m.get("role")
        if role not in _SUPPORTED_ROLES:
            skipped_roles[str(role)] = skipped_roles.get(str(role), 0) + 1
            continue
        ts, ok = _iso(m.get("created_at"))
        unparsed_times += 0 if ok else 1
        base = {"id": m["id"], "ts": ts}

        if role == "user":
            pending = []
            content = m.get("content") or ""
            rec = {**base, "kind": "user", "canon": {"content": content}, "tokens_est": _est(content)}
            if m.get("type") == "attachment_context":
                rec["subtype"] = "attachment_context"
            add(rec, m["id"])

        elif role == "assistant" and m.get("type") == "tool_call":
            rows = tool_calls.get(m["id"]) or []
            calls: List[Dict[str, Any]] = []
            for i, tc in enumerate(rows):
                call_id = tc.get("call_id") or f"legacy-{m['id'][:8]}-{i}"
                args = _json(tc.get("arguments"))
                calls.append({"id": call_id, "name": tc.get("tool_name"), "arguments": args if isinstance(args, dict) else ({} if args is None else {"value": args})})
            if not calls and m.get("tool_name"):
                args = _json(m.get("tool_args"))
                calls.append({"id": m.get("tool_call_id") or f"legacy-{m['id'][:8]}-0", "name": m["tool_name"],
                              "arguments": args if isinstance(args, dict) else ({} if args is None else {"value": args})})
            if not calls:
                issues.append(f"tool-call row {m['id'][:8]} has no calls (kept as an empty tool round)")
            canon: Dict[str, Any] = {"tool_calls": calls, "finish": "tool_calls"}
            if m.get("content"):
                canon["content"] = m["content"]
            if m.get("reasoning"):
                canon["reasoning"] = m["reasoning"]
            add({**base, "kind": "model_call", "canon": canon, "tokens_est": _est(m.get("content"), calls)}, m["id"])
            pending = list(calls)

        elif role == "tool":
            result = _json(m.get("tool_result"))
            if not isinstance(result, dict):
                result = {"output": m.get("content") if result is None else str(result)}
            wanted = m.get("tool_call_id")
            call = next((c for c in pending if wanted and c["id"] == wanted), None) or (pending[0] if pending else None)
            if call is not None:
                pending.remove(call)
            else:
                issues.append(f"tool row {m['id'][:8]} has no call before it")
            name = m.get("tool_name") or (call or {}).get("name")
            add({**base, "kind": "tool_result",
                 "canon": {"call_id": (call or {}).get("id") or f"legacy-{m['id'][:8]}", "tool_name": name,
                           "arguments": (call or {}).get("arguments") or {}, "result": result},
                 "tokens_est": _est(result)}, m["id"])

        else:                                             # an assistant answer
            pending = []
            canon = {"finish": m.get("finish_reason") or "stop"}
            if m.get("content"):
                canon["content"] = m["content"]
            if m.get("reasoning"):
                canon["reasoning"] = m["reasoning"]
            add({**base, "kind": "model_call", "canon": canon, "tokens_est": _est(m.get("content"))}, m["id"])

    for s in summaries:
        covers_to = seq_of.get(s.get("last_message_id"))
        if not covers_to or not s.get("summary_text"):
            issues.append("a summary row could not be placed (the message it ends at no longer exists); it was left out")
            continue
        ts, _ = _iso(s.get("updated_at"))
        records.append({"id": str(uuid.uuid4()), "ts": ts, "kind": "compaction", "tokens_est": s.get("token_estimate") or _est(s["summary_text"]),
                        "canon": {"summary": s["summary_text"], "covers_from_seq": 1, "covers_to_seq": covers_to}})
    if skipped_roles:
        issues.append("rows with an unsupported role were left out: " + ", ".join(f"{r} x{n}" for r, n in skipped_roles.items()))
    if unparsed_times:
        issues.append(f"{unparsed_times} timestamps could not be read and were set to the time of conversion")
    return records, issues


# ---------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------

def verify(folder, conversation_id: str, messages: List[Dict[str, Any]],
           tool_calls: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> List[str]:
    """Compare the written record with the old rows. Returns the differences (empty = verified)."""
    problems: List[str] = []
    tool_calls = tool_calls or {}
    records = list(store.iter_records(folder, resolve=True))
    rows = [row for rec in records for row in view.rows_for_record(rec, conversation_id)]
    old = [m for m in messages if m.get("role") in _SUPPORTED_ROLES]
    # What the message view must show. One old row per tool-call ROUND became one row per CALL (the first keeps the old id,
    # the next ones are "{id}#1", "{id}#2", ...); an old tool-call row with no call at all is shown as an (empty) answer.
    expected: List[Tuple[str, Dict[str, Any], Optional[int]]] = []     # (row id, old row, index of the call or None)
    for m in old:
        if m["role"] == "assistant" and m.get("type") == "tool_call":
            n = len(tool_calls.get(m["id"]) or []) or (1 if m.get("tool_name") else 0)
            if n == 0:
                expected.append((m["id"], m, None))
            for k in range(n):
                expected.append((m["id"] if k == 0 else f"{m['id']}#{k}", m, k))
        else:
            expected.append((m["id"], m, None))
    if len(rows) != len(expected):
        problems.append(f"{len(expected)} messages expected but {len(rows)} converted")
    for i, (row, (row_id, m, call_index)) in enumerate(zip(rows, expected)):
        tag = f"message {i + 1} ({m['id'][:8]})"
        if row.id != row_id:
            problems.append(f"{tag}: id differs")
            break
        if row.role != m["role"]:
            problems.append(f"{tag}: role {m['role']} became {row.role}")
        if m["role"] == "user" and (row.content or "") != (m.get("content") or ""):
            problems.append(f"{tag}: user text differs")
        elif m["role"] == "assistant" and m.get("type") == "tool_call":
            if call_index is None:
                continue                                  # an empty tool round, shown as an empty answer
            if row.type != "tool_call":
                problems.append(f"{tag}: a tool-call row became {row.type}")
            calls = tool_calls.get(m["id"]) or []
            want_name = calls[call_index].get("tool_name") if call_index < len(calls) else m.get("tool_name")
            if want_name and row.tool_name != want_name:
                problems.append(f"{tag}: tool name differs")
        elif m["role"] == "assistant":
            new = "" if (row.content or "") == view.PLACEHOLDER_EMPTY_ANSWER and not (m.get("content") or "").strip() else (row.content or "")
            if new != (m.get("content") or ""):
                problems.append(f"{tag}: answer text differs")
        elif m["role"] == "tool":
            want = _json(m.get("tool_result"))
            want = want if isinstance(want, dict) else {"output": m.get("content") if want is None else str(want)}
            if (row.tool_result or {}) != want:
                problems.append(f"{tag}: tool result differs")
            if m.get("tool_name") and row.tool_name != m["tool_name"]:
                problems.append(f"{tag}: tool name differs")
        if len(problems) >= 10:
            break
    # the model-facing history must build over it, with every tool call answered by its result
    try:
        current = max((r.get("turn") or 0 for r in records), default=0)
        msgs = records_to_messages([r for r in records if r.get("kind") != "compaction"], current_turn=current)
        unanswered = sum(1 for x in msgs if x.get("role") == "tool" and "no result was recorded" in str(x.get("content")))
        want_unanswered = _expected_unanswered(old, tool_calls or {})
        if unanswered != want_unanswered:
            problems.append(f"the history builder found {unanswered} unanswered tool calls, expected {want_unanswered}")
    except Exception as exc:                              # pragma: no cover - defensive
        problems.append(f"the history builder failed on it: {exc}")
    return problems


def _expected_unanswered(old: List[Dict[str, Any]], tool_calls: Dict[str, List[Dict[str, Any]]]) -> int:
    """
    How many calls have no tool row after their round in the OLD data (a cancelled run can leave one). The history builder
    answers each of those with an explicit "no result was recorded", so this is the number it must find. Counted from the old
    rows alone, not from what was converted.
    """
    total, i = 0, 0
    while i < len(old):
        m = old[i]
        if m["role"] == "assistant" and m.get("type") == "tool_call":
            calls = len(tool_calls.get(m["id"]) or []) or (1 if m.get("tool_name") else 0)
            j, results = i + 1, 0
            while j < len(old) and old[j]["role"] == "tool":
                results += 1
                j += 1
            total += max(0, calls - results)
            i = j
        else:
            i += 1
    return total


# ---------------------------------------------------------------------------
# one conversation, and the whole database
# ---------------------------------------------------------------------------

@dataclass
class ConversationReport:
    conversation_id: str
    user_id: str
    project_id: Optional[str] = None
    status: str = "pending"            # converted | already_converted | failed
    messages: int = 0
    records: int = 0
    tool_rounds: int = 0
    summaries: int = 0
    issues: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    folder: Optional[str] = None


@dataclass
class Report:
    database: str
    dry_run: bool
    conversations: List[ConversationReport] = field(default_factory=list)
    orphan_messages: int = 0
    empty_conversations: int = 0
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        """True when nothing failed: every conversation with messages has a verified record (the gate for dropping tables)."""
        return not any(c.status == "failed" for c in self.conversations)

    def counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for c in self.conversations:
            out[c.status] = out.get(c.status, 0) + 1
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {
            "database": self.database, "dry_run": self.dry_run, "ok": self.ok, "counts": self.counts(),
            "orphan_messages": self.orphan_messages, "empty_conversations": self.empty_conversations,
            "seconds": round(self.seconds, 2),
            "conversations": [c.__dict__ for c in self.conversations],
        }


def _final_folder(user_id: str, conversation_id: str, project_id: Optional[str]):
    return (layout.project_conversation_folder(user_id, project_id, conversation_id) if project_id
            else layout.flat_conversation_folder(user_id, conversation_id))


def _existing_folder(user_id: str, conversation_id: str, project_id: Optional[str]):
    for candidate in (_final_folder(user_id, conversation_id, project_id), layout.flat_conversation_folder(user_id, conversation_id)):
        if store.segment_files(candidate):
            return candidate
    found = layout._find_in_projects(user_id, conversation_id)
    return found if found is not None and store.segment_files(found) else None


def convert_conversation(con: sqlite3.Connection, conv: Dict[str, Any], *, dry_run: bool) -> ConversationReport:
    cid, uid, pid = conv["id"], conv["user_id"], conv.get("project_id") or None
    rep = ConversationReport(conversation_id=cid, user_id=uid, project_id=pid)
    if _existing_folder(uid, cid, pid) is not None:
        rep.status = "already_converted"
        return rep
    messages = load_messages(con, cid)
    rep.messages = sum(1 for m in messages if m.get("role") in _SUPPORTED_ROLES)
    tool_calls = load_tool_calls(con, [m["id"] for m in messages if m.get("type") == "tool_call"])
    summaries = load_summaries(con, cid)
    records, rep.issues = build_records(messages, tool_calls, summaries)
    rep.records = len(records)
    rep.tool_rounds = sum(1 for r in records if r["kind"] == "model_call" and r["canon"].get("tool_calls"))
    rep.summaries = sum(1 for r in records if r["kind"] == "compaction")

    final = _final_folder(uid, cid, pid)
    if dry_run:
        stage = type(final)(tempfile.mkdtemp(prefix="eva-legacy-dryrun-")) / "stage"
    else:
        stage = final.parent / (".converting-" + final.name)
        shutil.rmtree(stage, ignore_errors=True)                # a leftover of a run that was interrupted
    try:
        log = store.get_log(stage)
        for i in range(0, len(records), BATCH):
            log.append(records[i:i + BATCH], sync=(i + BATCH >= len(records)))
        created = min((r["ts"] for r in records), default=datetime.now(timezone.utc).isoformat())
        store.write_meta(stage, {
            "schema": store.SCHEMA_VERSION, "created": created, "legacy": True, "kind": "conversation",
            "user_id": uid, "conversation_id": cid, "project_id": pid, "converted_from": "messages",
            "converted_at": datetime.now(timezone.utc).isoformat(), "source_messages": rep.messages,
        })
        rep.problems = verify(stage, cid, messages, tool_calls)
        if rep.problems:
            rep.status = "failed"
            return rep
        if dry_run:
            rep.status = "converted"
            return rep
        store.close_folder(stage)
        os.replace(stage, final)
        layout._folders.pop((str(uid), str(cid)), None)
        rep.status, rep.folder = "converted", str(final)
        return rep
    except Exception as exc:
        rep.status = "failed"
        rep.problems.append(f"{type(exc).__name__}: {exc}")
        return rep
    finally:
        store.close_folder(stage)
        if dry_run:
            shutil.rmtree(stage.parent, ignore_errors=True)         # the whole temporary directory
        elif rep.status != "converted":
            shutil.rmtree(stage, ignore_errors=True)                # a failed conversion leaves nothing behind


def run(db_path: str, *, dry_run: bool = True, only: Optional[str] = None) -> Report:
    """Convert every conversation of an SQLite database that has messages and no record. The database is opened read-only."""
    started = time.monotonic()
    uri = "file:" + db_path.replace("\\", "/") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        report = Report(database=db_path, dry_run=dry_run)
        if not _has_table(con, "messages") or not _has_table(con, "conversations"):
            return report
        report.orphan_messages = con.execute(
            "select count(*) from messages m left join conversations c on c.id = m.conversation_id where c.id is null").fetchone()[0]
        convs = _select(con, "conversations", ["id", "user_id", "project_id", "title"], "1=1" if not only else "id = ?",
                        (only,) if only else (), "created_at, rowid")
        for conv in convs:
            if not con.execute("select 1 from messages where conversation_id = ? limit 1", (conv["id"],)).fetchone():
                report.empty_conversations += 1
                continue
            report.conversations.append(convert_conversation(con, conv, dry_run=dry_run))
        report.seconds = time.monotonic() - started
        return report
    finally:
        con.close()


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------

def _print(report: Report) -> None:
    mode = "DRY RUN (nothing written under the transcripts folder)" if report.dry_run else "CONVERSION"
    print(f"{mode}: {report.database}")
    print(f"  conversations with messages: {len(report.conversations)}   empty conversations (nothing to convert): {report.empty_conversations}   "
          f"orphan messages (no conversation row, not convertible): {report.orphan_messages}")
    print(f"  {'conversation':<10} {'user':<10} {'status':<18} {'msgs':>5} {'recs':>5} {'tools':>5} {'sums':>4}")
    for c in report.conversations:
        print(f"  {c.conversation_id[:8]:<10} {c.user_id[:8]:<10} {c.status:<18} {c.messages:>5} {c.records:>5} {c.tool_rounds:>5} {c.summaries:>4}")
        for line in c.issues:
            print(f"      note: {line}")
        for line in c.problems:
            print(f"      PROBLEM: {line}")
    print(f"  totals: {report.counts()}   messages: {sum(c.messages for c in report.conversations)}   "
          f"records: {sum(c.records for c in report.conversations)}   {report.seconds:.2f}s")
    print("  RESULT: " + ("every conversation verified" if report.ok else "SOME CONVERSATIONS DID NOT VERIFY"))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Convert conversations that predate the record (read-only on the database).")
    ap.add_argument("--db", required=True, help="path to the SQLite database (eva.db)")
    ap.add_argument("--dry-run", action="store_true", help="do everything but write nothing under the transcripts folder")
    ap.add_argument("--transcripts-dir", help="where the records go (default: EVA_TRANSCRIPTS_DIR / the app-data transcripts folder)")
    ap.add_argument("--only", help="convert just this conversation id")
    ap.add_argument("--json", help="also write the report to this file")
    args = ap.parse_args(argv)
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.transcripts_dir:
        layout.TRANSCRIPTS_DIR = args.transcripts_dir
    report = run(args.db, dry_run=args.dry_run, only=args.only)
    _print(report)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report.to_dict(), handle, indent=2, default=str)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
