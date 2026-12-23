# core/record/delegations.py
"""
The subagent threads of a conversation or a daemon run, read back from the record (G-003 / T-04, 2026-12-02).

Every subagent invocation has its own lane in the record (core/record/context.py ``lane_sink``): the model calls, the tool calls and
their results, and, since 2026-12-02, an opening and a closing ``delegation`` event (core/progress/delegation.py) that say who it was,
on which model, which call delegated to it, how long it took, how many tokens it used and what it answered. This module lists the
delegations of one conversation or daemon run and reads one thread, with the same limits as the daemon run detail
(core/record/daemon_run.py): every text is clipped, the answer has a size cap, a tool result that touched a protected file is left out
and managed credentials are masked.

A lane written before 2026-12-02 has no ``delegation`` events: it is listed with what its name and records show (the agent's name,
the model of its first call) and no ``parent_call_id``. Synchronous (callers use ``asyncio.to_thread``).

The list (2026-12-02, second pass): a delegation has the status the record says (``completed`` | ``failed`` | ``cancelled``); one with no
closing record is ``running`` only while this process is actually running it (core/progress/delegation.py keeps that list), otherwise
``interrupted`` (the run was cut off by a restart or a crash), so a reload never shows a dead delegation as live. A page is the newest
``limit`` delegations (put in order by when the lane was created, without reading any lane), a cursor (``before``) gives the next older
page, ``statuses`` keeps only some, and the row of a finished delegation is remembered until its records change, so a long conversation
is not read again and again.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Sequence

from core.progress import delegation as _dg
from core.record import daemon_run
from core.record.backend import StreamRef, get_backend
from core.record.lookup import _clip, _mask

MAX_DELEGATIONS = 100                  # the default page size
MAX_PAGE = 200
MAX_LIST_TEXT_CHARS = 1200
STATUSES = ("running", "completed", "failed", "cancelled", "interrupted", "unknown")
_FINAL = ("completed", "failed", "cancelled")
_LABEL_SUFFIX = re.compile(r"-[0-9a-f]{8}$")

_CACHE_MAX = 4000
_ROWS: "OrderedDict[Any, Dict[str, Any]]" = OrderedDict()      # lane signature -> the row of a finished delegation


class BadCursor(ValueError):
    """``before`` names a delegation this conversation does not have."""


def _label_of(lane_id: str) -> str:
    """The agent label a lane id starts with ('dyn-scribe-4f3a9c1d' -> 'dyn-scribe'; a registered agent's label is its id)."""
    return _LABEL_SUFFIX.sub("", lane_id)


def _canon(rec: Dict[str, Any]) -> Dict[str, Any]:
    return rec.get("canon") or {}


def _row_of(lane_id: str, records: List[Dict[str, Any]], *, live: bool = False, text_limit: int = MAX_LIST_TEXT_CHARS) -> Dict[str, Any]:
    """One delegation as a row, from its lane's records. ``live``: this process is running it now."""
    start: Dict[str, Any] = {}
    end: Dict[str, Any] = {}
    first_model: Dict[str, Any] = {}
    steps = 0
    pending: Dict[str, str] = {}                  # tool calls the last model call asked for that have no result yet: call id -> tool name
    for rec in records:
        kind = rec.get("kind")
        if kind == "delegation":
            canon = _canon(rec)
            if canon.get("phase") == "start" and not start:
                start = canon
            elif canon.get("phase") == "end":
                end = canon
        elif kind == "model_call" and not rec.get("purpose"):
            steps += 1
            first_model = first_model or rec
            pending = {str(tc.get("id")): str(tc.get("name")) for tc in (_canon(rec).get("tool_calls") or []) if isinstance(tc, dict)}
        elif kind == "tool_result":
            pending.pop(str(_canon(rec).get("call_id")), None)
    final_text = end.get("final_text")
    if isinstance(final_text, str):
        final_text, _ = _clip(_mask(final_text), text_limit)
    if end:
        status = end.get("status") or "completed"
    elif live:
        status = "running"
    elif start:
        status = "interrupted"                     # it began and never ended, and nothing is running it: cut off by a restart or a crash
    else:
        status = "unknown"
    return {
        "lane_id": lane_id,
        "agent_name": start.get("agent_name") or _label_of(lane_id),
        "parent_call_id": start.get("parent_call_id"),
        "parent_delegation": start.get("parent_delegation"),
        "depth": start.get("depth"),
        "provider": start.get("provider") or first_model.get("provider"),
        "model": start.get("model") or first_model.get("model"),
        "description": start.get("description"),
        "background": bool(start.get("background")),
        "execution_id": start.get("execution_id"),
        "started_at": start.get("started_at"),
        "status": status,
        "duration_ms": end.get("duration_ms"),
        "tokens": end.get("tokens"),
        "final_text": final_text,
        "steps": steps,
        "current_tool": (list(pending.values())[-1] if pending else None) if status == "running" else None,
        "stop_reason": _mask(end["stop_reason"]) if isinstance(end.get("stop_reason"), str) else None,
    }


def _owner_key(parent: StreamRef) -> tuple:
    """(user, id the running delegations of this parent are filed under): the conversation id, or the daemon id for a daemon run."""
    return parent.user_id, (parent.conversation_id if parent.kind == "conversation" else parent.daemon_id)


def _row_for(backend, parent: StreamRef, lane_id: str, live: bool) -> Dict[str, Any]:
    lane = parent.lane(lane_id)
    try:
        signature = backend.lane_signature(lane)
    except NotImplementedError:
        signature = None
    if signature is not None and not live:
        hit = _ROWS.get(signature)
        if hit is not None:
            _ROWS.move_to_end(signature)
            return dict(hit)
    records = list(backend.iter_records(lane, resolve=False))
    row = _row_of(lane_id, records, live=live)
    if signature is not None and row["status"] in _FINAL:
        _ROWS[signature] = dict(row)
        while len(_ROWS) > _CACHE_MAX:
            _ROWS.popitem(last=False)
    return row


def _newest_first(backend, parent: StreamRef, lanes: List[str]) -> List[str]:
    try:
        times = backend.lane_times(parent)
    except NotImplementedError:
        times = {}
    return sorted(lanes, key=lambda lane: (times.get(lane, 0.0), lane), reverse=True)


def list_delegations(parent: StreamRef, *, statuses: Optional[Sequence[str]] = None, limit: int = MAX_DELEGATIONS,
                     before: Optional[str] = None) -> Dict[str, Any]:
    """
    {record_available, delegations, total, next_before}: the newest ``limit`` delegations of one conversation or daemon run (the ones that
    start after ``before`` in newest-first order when it is given), oldest first within the page. ``statuses`` keeps only those statuses.
    ``total`` is the number of delegations the record has; ``next_before`` is the cursor of the next older page, or None at the end.
    Raises BadCursor for a ``before`` that is not one of this record's delegations.
    """
    backend = get_backend()
    lanes = backend.list_lanes(parent)
    if not lanes and not backend.exists(parent):         # a conversation whose only records are lanes has lanes but no stream of its own
        return {"record_available": False, "delegations": [], "total": 0, "next_before": None}
    limit = max(1, min(int(limit or MAX_DELEGATIONS), MAX_PAGE))
    wanted = set(statuses) if statuses else None
    live_ids = set(_dg.live_lanes(*_owner_key(parent)))

    ordered = _newest_first(backend, parent, lanes)
    if wanted is not None and wanted <= {"running"}:
        ordered = [lane for lane in ordered if lane in live_ids]       # only what runs now: no lane has to be read to know that
    if before is not None:
        if before not in ordered:
            raise BadCursor(before)
        ordered = ordered[ordered.index(before) + 1:]

    rows: List[Dict[str, Any]] = []
    scanned = 0
    for lane_id in ordered:
        scanned += 1
        row = _row_for(backend, parent, lane_id, lane_id in live_ids)
        if wanted is not None and row["status"] not in wanted:
            continue
        rows.append(row)
        if len(rows) >= limit:
            break
    more = scanned < len(ordered)
    next_before = (rows[-1]["lane_id"] if rows else None) if more else None
    rows.sort(key=lambda r: (r["started_at"] is None, r["started_at"] or 0))
    return {"record_available": True, "delegations": rows, "total": len(lanes), "next_before": next_before}


def _closing_lists(parent: StreamRef, parent_call_id: Optional[str], agent_name: str) -> Optional[List[Dict[str, Any]]]:
    """The last checklist the record holds for this delegation (written when the run ended), or None."""
    if not parent_call_id:
        return None
    found = None
    for rec in get_backend().iter_records(parent, resolve=True):
        if rec.get("kind") == "tasks":
            canon = _canon(rec)
            if canon.get("parent_call_id") == parent_call_id and canon.get("agent") == agent_name:
                found = canon.get("tasks")
    return found if isinstance(found, list) else None


def read_thread(parent: StreamRef, lane_id: str, user_patterns: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
    """{delegation, steps, truncated, tasks} of one delegation, or None when this record has no such lane."""
    backend = get_backend()
    lane = parent.lane(lane_id)
    if lane_id not in backend.list_lanes(parent) or not backend.exists(lane):
        return None
    records = list(backend.iter_records(lane, resolve=True))
    row = _row_of(lane_id, records, live=lane_id in _dg.live_lanes(*_owner_key(parent)), text_limit=daemon_run.MAX_TEXT_CHARS)
    detail = daemon_run.describe_ref(lane, user_patterns)
    return {"delegation": row, "steps": detail["steps"], "truncated": detail["truncated"],
            "tasks": _closing_lists(parent, row["parent_call_id"], row["agent_name"])}
