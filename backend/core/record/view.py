# core/record/view.py
"""
The read side of the record (TR-07, phase 2): what a reader gets when it asks "what is in this conversation".

Three ideas live here and nowhere else:

  LIVE      A record is live unless an active ``revert`` record supersedes it. A revert is itself superseded (undone) by
            a later revert, so "undo" is just another append. Reverts and everything they cover are never shown to a
            reader, in particular never to the model (decision 10).
  MESSAGE   The API and the UI see messages. One record can be several messages (a model call with three tool calls is
            three tool_call rows); a record that is not a conversation turn (a background call, a gate, a compaction)
            is none. The id of a message is the id of its record (a second or third call of one round is
            ``{record id}#1``, ``#2``).
  TRUNCATE  The one primitive behind retry, edit and rewind: supersede from a record to the end, whole turns only.

"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core.record.backend import StreamRef, get_backend
from core.record.store import NON_TURN_SUBTYPES

PLACEHOLDER_EMPTY_ANSWER = "I wasn't able to generate a response for this request. Please try rephrasing or ask again."


# ---------------------------------------------------------------------------
# live records
# ---------------------------------------------------------------------------

def _range(rec: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    value = (rec.get("canon") or {}).get("supersedes")
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return int(value[0]), int(value[1])
        except (TypeError, ValueError):
            return None
    return None


class _Superseded:
    """The set of seq ranges that active reverts cover. Fed newest record first."""

    def __init__(self) -> None:
        self.ranges: List[Tuple[int, int]] = []

    def covers(self, seq: int) -> bool:
        return any(a <= seq <= b for a, b in self.ranges)

    def covers_record(self, rec: Dict[str, Any]) -> bool:
        """
        Is this record superseded? A compaction is judged by what it SUMMARISES, not by where it sits: one that only
        stands for records before the cut survives (they are still live), one that stands for anything at or after the
        cut goes with them.
        """
        if rec.get("kind") == "compaction":
            to_seq = (rec.get("canon") or {}).get("covers_to_seq")
            if isinstance(to_seq, int):
                return any(a <= to_seq and a <= rec["seq"] <= b for a, b in self.ranges)
        return self.covers(rec["seq"])

    def feed_revert(self, rec: Dict[str, Any]) -> None:
        """A revert is active unless a later active revert covers it (an undo)."""
        if self.covers(rec["seq"]):
            return
        rng = _range(rec)
        if rng:
            self.ranges.append(rng)


def iter_live_backward(ref: StreamRef, *, resolve: bool = False) -> Iterator[Dict[str, Any]]:
    """Live records, newest first. ``revert`` records are consumed, never yielded."""
    sup = _Superseded()
    for rec in get_backend().iter_records_backward(ref, resolve=resolve):
        if rec.get("kind") == "revert":
            sup.feed_revert(rec)
            continue
        if sup.covers_record(rec):
            continue
        yield rec


def live_records(ref: StreamRef, *, resolve: bool = False) -> List[Dict[str, Any]]:
    """Every live record, oldest first."""
    out = list(iter_live_backward(ref, resolve=resolve))
    out.reverse()
    return out


def last_seq(ref: StreamRef) -> int:
    for rec in get_backend().iter_records_backward(ref):
        return int(rec["seq"])
    return 0


# ---------------------------------------------------------------------------
# messages
# ---------------------------------------------------------------------------

@dataclass
class MessageRow:
    id: str
    conversation_id: str
    role: str                                   # user | assistant | tool
    content: Optional[str]
    type: Optional[str]                         # None | text | tool_call | tool_result | attachment_context | plan | approval | error
    created_at: datetime
    seq: int = 0
    turn: int = 0
    tool_name: Optional[str] = None
    tool_args: Optional[Dict[str, Any]] = None
    tool_result: Optional[Dict[str, Any]] = None
    tool_call_id: Optional[str] = None
    reasoning: Optional[str] = None
    finish_reason: Optional[str] = None
    record_id: str = ""
    record_kind: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)
    detail: Optional[Dict[str, Any]] = None     # what a notice row (plan, approval, error) is about; its shape depends on ``type``


# Rows that are not the conversation's words but something that happened while it ran (the plan that was carried out, a
# decision at an approval gate, the failure that ended a run). The UI shows them; the model, the title generator, the memory
# extractor and the other readers never see them.
NOTICE_TYPES = ("plan", "approval", "error", "summary", "tasks", "question", "suggestion", "removal")

_PLAN_STEP_FIELDS = ("index", "title", "description", "tool_hint", "status", "result_summary", "verified", "verification_notes",
                     "replaced")


def record_id_of(message_id: str) -> str:
    """The record a message id points to (a later call of a multi-call round is ``{record id}#n``)."""
    return str(message_id).split("#", 1)[0]


def _ts(rec: Dict[str, Any]) -> datetime:
    try:
        value = datetime.fromisoformat(str(rec.get("ts")))
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def is_main_call(rec: Dict[str, Any]) -> bool:
    """A model call of the conversation itself, not a background call (the forced answer at the step limit counts)."""
    return rec.get("kind") == "model_call" and rec.get("purpose") in (None, "forced_answer") and not rec.get("lane")


def rows_for_record(rec: Dict[str, Any], conversation_id: str) -> List[MessageRow]:
    kind = rec.get("kind")
    canon = rec.get("canon") or {}
    base = dict(conversation_id=conversation_id, created_at=_ts(rec), seq=rec["seq"], turn=rec.get("turn", 0),
                record_id=rec["id"], record_kind=kind or "")
    if kind == "user":
        subtype = rec.get("subtype")
        kind_of_row = ("attachment_context" if subtype == "attachment_context"
                       else "message" if subtype in ("chat_message", "chat_message_wake") else None)       # P-30: from a parent or a child
        detail = canon.get("message") if kind_of_row == "message" else None      # P-30: how it arrived and from whom
        return [MessageRow(id=rec["id"], role="user", content=canon.get("content") or "", type=kind_of_row, detail=detail, **base)]
    if kind == "model_call" and is_main_call(rec):
        calls = canon.get("tool_calls") or []
        if calls:
            rows = []
            for i, call in enumerate(calls):
                rows.append(MessageRow(
                    id=rec["id"] if i == 0 else f"{rec['id']}#{i}", role="assistant",
                    content=(canon.get("content") or None) if i == 0 else None, type="tool_call",
                    tool_name=call.get("name"), tool_args=call.get("arguments") if isinstance(call.get("arguments"), dict) else None,
                    tool_call_id=call.get("id"), reasoning=(canon.get("reasoning") or None) if i == 0 else None, **base))
            return rows
        return [MessageRow(id=rec["id"], role="assistant", content=canon.get("content") or PLACEHOLDER_EMPTY_ANSWER,
                           type="text", reasoning=canon.get("reasoning") or None,
                           finish_reason=canon.get("finish"), **base)]
    if kind in ("plan", "gate", "error", "tasks"):
        return _notice_rows(rec, canon, kind, base)
    if kind == "tool_result":
        result = canon.get("result") if isinstance(canon.get("result"), dict) else {"output": str(canon.get("result"))}
        return [MessageRow(id=rec["id"], role="tool", content=json.dumps(result, ensure_ascii=False), type="tool_result",
                           tool_name=canon.get("tool_name"), tool_result=result, tool_call_id=canon.get("call_id"), **base)]
    return []


def _notice_rows(rec: Dict[str, Any], canon: Dict[str, Any], kind: str, base: Dict[str, Any]) -> List[MessageRow]:
    """
    The plan that was carried out (one row, at the point it finished, with each step's closing status), a decision at an
    approval gate (one row when it is resolved; the opening of a gate is not a row), and the failure that ended a run.
    """
    event = canon.get("event")
    execution_id = canon.get("execution_id") or rec.get("execution_id")
    if kind == "plan" and event == "final":
        steps = [{k: s.get(k) for k in _PLAN_STEP_FIELDS if s.get(k) is not None} for s in (canon.get("steps") or []) if isinstance(s, dict)]
        done = sum(1 for s in steps if s.get("status") == "completed")
        skipped = sum(1 for s in steps if s.get("status") == "skipped")
        replans = int(canon.get("replans") or 0)
        status = canon.get("status") or "unknown"
        # Failures nothing resolved: a step that failed and was replaced by a revised plan is history, not a failure (the
        # live summary counts it the same way), and a plan that completed has none. An older record has no `replaced`
        # marks, so for a plan that did not complete this is the number of failed steps.
        failed = 0 if status == "completed" else sum(1 for s in steps if s.get("status") == "failed" and not s.get("replaced"))
        text = (f"Plan {status}: {done} of {len(steps)} steps" + (f", {failed} failed" if failed else "")
                + (f", {skipped} skipped" if skipped else "") + (f", {replans} replan{'s' if replans != 1 else ''}" if replans else ""))
        detail = {"execution_id": execution_id, "status": status, "goal": canon.get("goal"),
                  "success_criteria": canon.get("success_criteria") or [], "steps": steps,
                  "steps_total": len(steps), "steps_completed": done, "steps_failed": failed, "steps_skipped": skipped,
                  "replans": replans,
                  # A-20: the independent check of the finished plan: "success" | "pending" | "not_successful", its message and
                  # one result per success criterion (met: true | false | null). None when the check did not run.
                  "goal_verdict": canon.get("goal_verdict"), "goal_verification_message": canon.get("goal_verification_message"),
                  "goal_criteria_results": canon.get("goal_criteria_results")}
        return [MessageRow(id=rec["id"], role="assistant", content=text, type="plan", detail=detail, **base)]
    if kind == "plan" and event == "decided":
        decision = "timed_out" if canon.get("timed_out") else {"approve": "approved", "edit": "edited", "reject": "rejected"}.get(
            str(canon.get("decision")), str(canon.get("decision")))
        if canon.get("cancelled"):
            decision = "cancelled"
        reason = canon.get("reason")
        text = {"approved": "Plan approved", "edited": "Plan edited and approved", "rejected": "Plan rejected",
                "timed_out": "Plan approval timed out",
                "cancelled": "Stopped while the plan waited for approval"}.get(decision, f"Plan {decision}") + (f": {reason}" if reason else "")
        detail = {"execution_id": execution_id, "gate": "plan_approval", "decision": decision, "reason": reason,
                  "timed_out": bool(canon.get("timed_out"))}
        return [MessageRow(id=rec["id"], role="assistant", content=text, type="approval", detail=detail, **base)]
    if kind == "gate" and event == "resolved" and canon.get("gate") == "tool_approval":
        decision = "timed_out" if canon.get("timed_out") else ("approved" if canon.get("approved") else "denied")
        tool = canon.get("tool_name") or "tool"
        text = {"approved": f"Approved: {tool}", "denied": f"Denied: {tool}", "timed_out": f"Approval timed out: {tool}"}[decision]
        detail = {"execution_id": execution_id, "gate": "tool_approval", "decision": decision, "call_id": canon.get("call_id"),
                  "tool_name": canon.get("tool_name"), "scope": canon.get("scope"), "authority": canon.get("authority"),
                  "args_preview": canon.get("args_preview"), "note": canon.get("note"), "timed_out": bool(canon.get("timed_out"))}
        return [MessageRow(id=rec["id"], role="assistant", content=text, type="approval", tool_call_id=canon.get("call_id"),
                           detail=detail, **base)]
    if kind == "gate" and event == "resolved" and canon.get("gate") == "question":
        # UX-03: a question the model asked the user, with what was answered ("Asked: Database → SQLite")
        outcome = canon.get("outcome") or ("cancelled" if canon.get("cancelled") else "timed_out" if canon.get("timed_out") else "answered")
        questions = [q for q in (canon.get("questions") or []) if isinstance(q, dict)]
        answers = canon.get("answers") or {}
        skipped = [s for s in (canon.get("skipped") or []) if isinstance(s, str)]
        parts = []
        for q in questions:
            given = answers.get(q.get("question"))
            if given is not None:
                parts.append(f"{q.get('header') or q.get('question')} → " + (", ".join(given) if isinstance(given, list) else str(given)))
            elif q.get("question") in skipped:
                parts.append(f"{q.get('header') or q.get('question')} (skipped)")
        text = {"answered": "Asked: " + ("; ".join(parts) if parts else (canon.get("response") or "answered")),
                "dismissed": "Asked: " + ("; ".join(str(q.get("header") or q.get("question")) for q in questions) or "a question") + " (skipped)",
                "timed_out": "Asked: " + ("; ".join(str(q.get("header") or q.get("question")) for q in questions) or "a question") + " (no answer in time)",
                "cancelled": "Stopped while asking a question"}.get(outcome, "Asked a question")
        detail = {"execution_id": execution_id, "gate": "question", "call_id": canon.get("call_id"), "outcome": outcome,
                  "questions": questions, "answers": answers, "response": canon.get("response"), "skipped": skipped}
        return [MessageRow(id=rec["id"], role="assistant", content=text, type="question", tool_call_id=canon.get("call_id"),
                           detail=detail, **base)]
    if kind == "gate" and event == "offered" and canon.get("gate") == "suggestion":
        # Suggest a task: the model offered the user a task as a card. The row says what was offered; what became of the card
        # (open, started, dismissed ...) is the card's own state: GET /task-suggestions, joined on detail.suggestion_id.
        title = str(canon.get("title") or "a task")
        detail = {"execution_id": execution_id, "gate": "suggestion", "suggestion_id": canon.get("suggestion_id"), "title": title,
                  "description": canon.get("description") or ""}
        return [MessageRow(id=rec["id"], role="assistant", content=f"Suggested a task: {title}", type="suggestion", detail=detail, **base)]
    if kind == "gate" and event == "resolved" and canon.get("gate") == "removal":
        # P-29: the parent asked to remove finished children; what the user decided and what was removed
        detail = {"execution_id": execution_id, "gate": "removal", "call_id": canon.get("call_id"), "outcome": canon.get("outcome"),
                  "plan_summary": canon.get("plan_summary"), "results": canon.get("results")}
        return [MessageRow(id=rec["id"], role="assistant", content=canon.get("summary") or "Asked to remove finished chats",
                           type="removal", tool_call_id=canon.get("call_id"), detail=detail, **base)]
    if kind == "gate" and event == "resolved" and canon.get("gate") == "step_extension":
        decision = "timed_out" if canon.get("timed_out") else ("continued" if canon.get("continue") else "stopped")
        if canon.get("cancelled"):
            decision = "cancelled"
        text = {"continued": "Allowed more steps", "stopped": "Stopped at the step limit",
                "cancelled": "Stopped while asking about the step limit",
                "timed_out": "Step limit prompt timed out; stopped"}[decision]
        detail = {"execution_id": execution_id, "gate": "step_extension", "decision": decision,
                  "timed_out": bool(canon.get("timed_out"))}
        return [MessageRow(id=rec["id"], role="assistant", content=text, type="approval", detail=detail, **base)]
    if kind == "tasks":
        # T-04: a checklist of the run in its final state (the main agent's, a plan's, or one subagent's: agent + parent_call_id name it)
        tasks = [t for t in (canon.get("tasks") or []) if isinstance(t, dict)]
        done = sum(1 for t in tasks if t.get("status") == "done")
        open_ = sum(1 for t in tasks if t.get("status") == "not_finished")
        text = f"Checklist: {done} of {len(tasks)} done" + (f", {open_} not finished" if open_ else "")
        detail = {"execution_id": execution_id, "agent": canon.get("agent"), "parent_call_id": canon.get("parent_call_id"),
                  "source": canon.get("source"), "final": bool(canon.get("final")), "tasks": tasks}
        return [MessageRow(id=rec["id"], role="assistant", content=text, type="tasks", detail=detail, **base)]
    if kind == "error":
        detail = {"execution_id": execution_id, "error_type": canon.get("error_type"), "provider": canon.get("provider")}
        return [MessageRow(id=rec["id"], role="assistant", content=canon.get("message") or "The run failed.", type="error",
                           detail=detail, **base)]
    return []


class _SummaryMarkers:
    """
    Where the "summarize from here" summaries are shown (TR-08): one row at the point each begins. Fed with the live records
    NEWEST first (a summary is written after the turns it covers, so it is met before them). A range summary that a usual
    summary written later already covers, or that a newer range contains (a second summary from the same point), is not shown:
    the model does not read it either (history.py applies the same rules).
    """

    def __init__(self) -> None:
        self.prefix_end = 0
        self.taken: List[Tuple[int, int]] = []
        self.by_start: Dict[int, Dict[str, Any]] = {}

    def feed(self, rec: Dict[str, Any]) -> None:
        if rec.get("kind") != "compaction":
            return
        canon = rec.get("canon") or {}
        if canon.get("mode") != "range":
            if not self.prefix_end:
                self.prefix_end = int(canon.get("covers_to_seq") or 0)
            return
        a, b = int(canon.get("covers_from_seq") or 0), int(canon.get("covers_to_seq") or 0)
        if not a or a <= self.prefix_end or any(x <= a and b <= y for x, y in self.taken):
            return
        self.taken.append((a, b))
        self.by_start[a] = rec


def summary_row(comp: Dict[str, Any], start: Dict[str, Any], conversation_id: str) -> MessageRow:
    """The notice row of a range summary, placed where the summary starts (``start`` is the first record it covers)."""
    canon = comp.get("canon") or {}
    text = canon.get("summary") or ""
    detail = {"summary": text, "from_message_id": start["id"], "covers_from_seq": canon.get("covers_from_seq"),
              "covers_to_seq": canon.get("covers_to_seq"), "messages_covered": canon.get("messages_covered")}
    return MessageRow(id=comp["id"], conversation_id=conversation_id, role="assistant", content=text, type="summary",
                      created_at=_ts(comp), seq=start["seq"], turn=start.get("turn", 0), record_id=comp["id"],
                      record_kind="compaction", detail=detail)


def list_messages(ref: StreamRef, *, limit: int = 100, before_id: Optional[str] = None) -> Tuple[List[MessageRow], bool, Optional[str]]:
    """
    Up to ``limit`` messages, oldest first, newest page by default. ``before_id`` is a message id: return the messages
    older than it. Returns (rows, has_more, next_cursor) with the cursor as ``list_messages_paginated`` had it.
    """
    limit = max(1, min(int(limit), 200))
    cursor_seq: Optional[int] = None
    cursor_index = 0
    if before_id:
        rid = record_id_of(before_id)
        cursor_seq = get_backend().seq_of(ref, rid) if hasattr(get_backend(), "seq_of") else None
        if "#" in before_id:
            try:
                cursor_index = int(before_id.split("#", 1)[1])
            except ValueError:
                cursor_index = 0
    summary_cursor = False
    if cursor_seq is not None:
        found = get_backend().find(ref, record_id_of(before_id))
        if found is not None and found.get("kind") == "compaction" and (found.get("canon") or {}).get("mode") == "range":
            cursor_seq = int((found.get("canon") or {}).get("covers_from_seq") or 0)      # a summary row is cut where it starts
            summary_cursor = True
    collected: List[MessageRow] = []
    markers = _SummaryMarkers()
    for rec in iter_live_backward(ref, resolve=True):
        markers.feed(rec)                       # a summary is newer than what it covers, so it is met first
        if cursor_seq is not None and rec["seq"] > cursor_seq:
            continue
        rows = rows_for_record(rec, ref.conversation_id or "")
        if cursor_seq is not None and rec["seq"] == cursor_seq:
            rows = [] if summary_cursor else rows[:cursor_index]
        if rec["seq"] in markers.by_start and not (summary_cursor and rec["seq"] == cursor_seq):
            rows = [summary_row(markers.by_start[rec["seq"]], rec, ref.conversation_id or "")] + rows
        for row in reversed(rows):
            collected.append(row)
        if len(collected) > limit:
            break
    has_more = len(collected) > limit
    page = collected[:limit]
    page.reverse()
    return page, has_more, (page[0].id if has_more and page else None)


def all_messages(ref: StreamRef, *, with_notices: bool = False) -> List[MessageRow]:
    """
    Every live message, oldest first. The notice rows (plan, approval, error) are left out unless asked for: the readers that
    want the conversation's words (titles, memory, project notes, the trace) must never mistake them for something said.
    """
    rows: List[MessageRow] = []
    live = live_records(ref, resolve=True)
    markers = _SummaryMarkers()
    for rec in reversed(live):
        markers.feed(rec)
    for rec in live:
        if with_notices and rec["seq"] in markers.by_start:
            rows.append(summary_row(markers.by_start[rec["seq"]], rec, ref.conversation_id or ""))
        rows.extend(r for r in rows_for_record(rec, ref.conversation_id or "") if with_notices or r.type not in NOTICE_TYPES)
    return rows


def get_live_record(ref: StreamRef, record_id: str) -> Optional[Dict[str, Any]]:
    """Any live record (not a revert) by id, or None when it is unknown or superseded."""
    rec = get_backend().find(ref, record_id, resolve=True)
    if rec is None or rec.get("kind") == "revert":
        return None
    sup = _Superseded()
    for later in get_backend().iter_records_backward(ref):
        if later["seq"] <= rec["seq"]:
            break
        if later.get("kind") == "revert":
            sup.feed_revert(later)
    return None if sup.covers_record(rec) else rec


def denied_gate_decisions(ref: StreamRef, execution_id: str, from_record_id: str) -> List[Dict[str, Any]]:
    """
    The live records, from ``from_record_id`` on, of tool-approval decisions of this execution that were NOT approved (the user
    denied the call, or the prompt timed out). A cancelled run is rolled back from its first tool round, and that takes these
    with it; the caller writes them again so the user still sees, after a reload, that the call was refused.
    """
    start = get_live_record(ref, from_record_id)
    if start is None:
        return []
    found: List[Dict[str, Any]] = []
    for rec in live_records(ref, resolve=True):
        if rec["seq"] < start["seq"] or rec.get("kind") != "gate":
            continue
        canon = rec.get("canon") or {}
        if canon.get("event") != "resolved" or canon.get("gate") != "tool_approval" or canon.get("approved"):
            continue
        if (canon.get("execution_id") or rec.get("execution_id")) != execution_id:
            continue
        found.append(rec)
    return found


def get_message(ref: StreamRef, message_id: str) -> Optional[MessageRow]:
    rec = get_live_record(ref, record_id_of(message_id))
    if rec is None:
        return None
    for row in rows_for_record(rec, ref.conversation_id or ""):
        if row.id == message_id:
            return row
    return None


# ---------------------------------------------------------------------------
# truncate (retry, edit, rewind)
# ---------------------------------------------------------------------------

def _is_turn_start(rec: Dict[str, Any]) -> bool:
    return rec.get("kind") == "user" and rec.get("subtype") not in NON_TURN_SUBTYPES


async def truncate_from(ref: StreamRef, message_id: str, *, whole_turn: bool = True,
                        reason: str = "truncate", writer=None, extra: Optional[Dict[str, Any]] = None) -> int:
    """
    Supersede the message ``message_id`` and everything after it. With ``whole_turn`` the cut moves back to the start of
    the turn that holds it (an id that is not a user message cannot leave half a turn behind). Returns the number of
    messages that disappeared (0 when the id is not a live message of this conversation).
    """
    # The API cuts at a message. The exact cut for a cancelled run starts at the first record of that run, which may be a
    # plan record rather than a message, so it accepts any live record.
    rec = get_message_record(ref, message_id) if whole_turn else get_live_record(ref, record_id_of(message_id))
    if rec is None:
        return 0
    start = rec["seq"]
    if whole_turn and not _is_turn_start(rec) and rec.get("subtype") not in NON_TURN_SUBTYPES:
        for earlier in iter_live_backward(ref):
            if earlier["seq"] <= rec["seq"] and _is_turn_start(earlier):
                start = earlier["seq"]
                break
    live = [r for r in live_records(ref, resolve=True) if r["seq"] >= start]
    removed = sum(len(rows_for_record(r, ref.conversation_id or "")) for r in live)
    if writer is None:
        from core.record.recorder import RecordWriter  # noqa: PLC0415
        writer = RecordWriter(ref)
    await writer.revert(from_seq=start, to_seq=last_seq(ref), reason=reason, from_record_id=rec["id"], extra=extra)
    return removed


def get_message_record(ref: StreamRef, message_id: str) -> Optional[Dict[str, Any]]:
    """The live record behind a message id (user, model call or tool result), or None."""
    row = get_message(ref, message_id)
    if row is None:
        return None
    return get_backend().find(ref, row.record_id, resolve=True)


# ---------------------------------------------------------------------------
# helpers for the readers that only want the conversation's words
# ---------------------------------------------------------------------------

def conversation_messages(ref: StreamRef, *, include_tools: bool = False) -> List[MessageRow]:
    """Oldest first; the user's and the assistant's text (and, when asked, tool calls and results)."""
    rows = all_messages(ref)
    if include_tools:
        return rows
    return [r for r in rows if r.role in ("user", "assistant") and r.type != "tool_call"]
