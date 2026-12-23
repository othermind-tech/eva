# core/record/stopped.py
"""
What a stopped run leaves on the conversation (2026-12-03).

A cancelled run, or one that ended because a tool call was refused, is cut from the record from its first tool call on, so the model
never carries on with the abandoned work (the user's message stays). Cutting took with it things that are not the model's to forget
and not the user's to lose. They are written again after the cut:

  * what the run did that is still done: every action record, so a rewind still knows it (and can still undo an entity change), and
    a note for the model ("Already done outside this conversation"), so it does not send the same request or make the same commit again
  * the checklist as it ended, and the plan marked as stopped: for the screen only, the model never reads them
  * the refused tool calls, so a reload still shows the user said no, and a stop made while the step limit was being asked about

The messages, tool calls and results of the run stay cut.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from core.record import view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter

logger = logging.getLogger(__name__)

_IN_FLIGHT = ("running", "verifying", "in_progress")


def _stopped_plan(canon: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(canon)
    out["stopped"] = True
    if out.get("status") not in ("failed", "cancelled"):
        out["status"] = "cancelled"
    out["steps"] = [{**s, "status": "cancelled"} if isinstance(s, dict) and s.get("status") in _IN_FLIGHT else s
                    for s in (out.get("steps") or [])]
    return out


def _to_keep(ref: StreamRef, execution_id: str, start: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """(kind, canon) of what is written again, in the order it happened. Read before the cut."""
    denials = {r["id"] for r in view.denied_gate_decisions(ref, execution_id, start["id"])}
    found: List[Tuple[int, str, Dict[str, Any]]] = []
    plan: Optional[Tuple[int, str, Dict[str, Any]]] = None
    lists: Dict[str, Tuple[int, str, Dict[str, Any]]] = {}            # one per agent: its last state
    open_questions: Dict[Any, Tuple[int, Dict[str, Any]]] = {}        # UX-03: asked, not yet answered, by call id
    for rec in view.live_records(ref, resolve=True):
        if rec["seq"] < start["seq"]:
            continue
        kind, canon = rec.get("kind"), rec.get("canon") or {}
        mine = (canon.get("execution_id") or rec.get("execution_id")) == execution_id
        if kind == "effect":
            # Every one, whichever run made it (a background subagent writes here too): the cut would take them all.
            found.append((rec["seq"], kind, {**canon, "when": canon.get("when") or rec.get("ts")}))
        elif kind == "gate" and rec["id"] in denials:
            found.append((rec["seq"], kind, dict(canon)))
        elif kind == "gate" and mine and canon.get("gate") == "step_extension" and canon.get("cancelled"):
            found.append((rec["seq"], kind, dict(canon)))      # stopped while it asked: the reload says so
        elif kind == "gate" and mine and canon.get("gate") == "question":
            # UX-03: a question the run was stopped at. The run is cut as soon as it ends, which can be before the question's own
            # wait has noticed the Stop and written its "resolved", so a question still open here counts as stopped (below).
            if canon.get("event") == "requested":
                open_questions[canon.get("call_id")] = (rec["seq"], canon)
            elif canon.get("event") == "resolved":
                open_questions.pop(canon.get("call_id"), None)
                if canon.get("cancelled"):
                    found.append((rec["seq"], kind, dict(canon)))
        elif kind == "plan" and mine and canon.get("event") == "final":
            plan = (rec["seq"], kind, _stopped_plan(canon))
        elif kind == "tasks" and mine and not canon.get("parent_call_id"):
            # A subagent's list belongs to a tool call that is cut; the run's own lists have nothing to hang from but the turn.
            lists[str(canon.get("agent"))] = (rec["seq"], kind, dict(canon))
    found.extend(lists.values())
    for call_id, (seq, asked) in open_questions.items():
        found.append((seq, "gate", {"gate": "question", "event": "resolved", "call_id": call_id, "questions": asked.get("questions") or [],
                                    "outcome": "cancelled", "answers": {}, "response": None, "cancelled": True, "timed_out": False,
                                    "execution_id": execution_id}))
    if plan:
        found.append(plan)
    return [(kind, canon) for _seq, kind, canon in sorted(found, key=lambda f: f[0])]


async def cut_stopped_run(user_id: str, conversation_id: str, project_id: Optional[str], execution_id: str,
                          first_record_id: str) -> int:
    """Cut the stopped run from ``first_record_id`` on and put back what must stay. Returns the number of messages removed."""
    from core.restore import ledger  # noqa: PLC0415

    ref = StreamRef.conversation(user_id, conversation_id, project_id)
    start = view.get_live_record(ref, first_record_id)
    if start is None:
        return 0
    keep: List[Tuple[str, Dict[str, Any]]] = []
    notes: List[Dict[str, Any]] = []
    try:
        keep = _to_keep(ref, execution_id, start)
        notes = [{**n, "from_stopped_run": True} for n in ledger.collect_carryover(ref, start["seq"], keep_changes=True)]
    except Exception:                       # the cut matters most: it happens even when what to keep cannot be worked out
        logger.warning("Could not work out what a stopped run leaves behind", exc_info=True)

    removed = await view.truncate_from(ref, first_record_id, whole_turn=False, reason="cancelled_execution")
    writer = RecordWriter.for_conversation(user_id, conversation_id, project_id=project_id, execution_id=execution_id)
    for kind, canon in keep:
        await writer.event(kind, canon)
    await ledger.write_carried(writer, notes)
    return removed
