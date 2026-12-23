# api/delegations.py
"""
G-003 / T-04 (2026-12-02): the subagent threads of a conversation or a daemon run, read back after a reload.

  GET /conversations/{conversation_id}/delegations                       the delegations of a conversation (the newest page, oldest first within it)
  GET /conversations/{conversation_id}/delegations/{lane_id}             one delegation's thread
  POST /conversations/{conversation_id}/delegations/{lane_id}/cancel     stop this one delegation; the run it belongs to carries on
  GET /daemons/{name}/runs/{run_id}/delegations                          the same for one run of a daemon
  GET /daemons/{name}/runs/{run_id}/delegations/{lane_id}

``run_id`` is the run's ``execution_id`` (what ``GET /daemons/{name}/runs/last`` returns). A row says who the subagent was, which model
it ran on, which tool call delegated to it (``parent_call_id``, the key the live ``subagent`` and ``tasks`` events use, so a client can
match a live delegation to its stored one), how long it took, its tokens and its answer; the thread adds its steps in the shape of the
daemon run detail (model text, tool calls with results, approvals, errors) and the last checklist it kept. Bounded and masked like
that detail. See core/record/delegations.py. A conversation or run with no record answers ``record_available: false``, not an error.

The list takes ``?status=running`` (one or several, comma-separated: running, completed, failed, cancelled, interrupted), ``?limit=`` (1 to 200,
default 100) and ``?before=<lane_id>`` (the ``next_before`` of the page before; the next older page). The answer has ``total`` (the delegations
the record has, whatever the filter) and ``next_before`` (null at the end). ``status=running`` reads no lane at all.

Stopping one delegation (2026-12-02): the delegation ends as ``cancelled``; whoever delegated to it (the main agent, or the subagent above it)
gets a result that says the user stopped it, with what it had so far, and carries on. Other delegations of the same call keep running.

A stop overrides the request that asked for the work. The stop call takes an optional body ``{"reason": "..."}`` (up to 500 characters);
the models of the run are told what was stopped and why, and for the rest of that run a call that starts a subagent asks the user first
(``approval_required`` with scope ``delegation``; rejecting does not stop the run). core/progress/user_stops.py.
"""

import asyncio
import re
from typing import Annotated, Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api import deps as _deps
from core.progress import delegation as _dg
from core.progress import user_stops as _user_stops
from core.auth.dependencies import get_current_auth
from core.db.repository import DBRepo
from core.daemons.registry import daemon_registry
from core.record import delegations as _delegations
from core.record.backend import StreamRef

router = APIRouter()
_Limit = Annotated[int, Query(ge=1, le=_delegations.MAX_PAGE)]          # a page of 1 to 200 delegations
_SAFE_ID = re.compile(r"^[A-Za-z0-9._\-]{1,200}$")


class DelegationRow(BaseModel):
    lane_id: str
    agent_name: str
    parent_call_id: Optional[str] = None       # the tool call that delegated to it (the key of the live `subagent` and `tasks` events)
    parent_delegation: Optional[str] = None    # the delegation this one runs inside (a subagent that delegated again), or null
    depth: Optional[int] = None                # levels below the main agent (1 = started by the main agent)
    provider: Optional[str] = None
    model: Optional[str] = None
    description: Optional[str] = None
    background: bool = False                   # it outlives the run that started it (the run's `done` does not end it)
    execution_id: Optional[str] = None         # a background delegation's own execution id (/events/stream, POST /executions/{id}/cancel)
    started_at: Optional[float] = None         # epoch seconds
    status: str = "unknown"                    # running | completed | failed | cancelled | interrupted (cut off, nothing runs it) | unknown (old record)
    duration_ms: Optional[int] = None
    tokens: Optional[Dict[str, int]] = None    # {"prompt": n, "completion": n}
    final_text: Optional[str] = None           # the answer; for a cancelled one, what it had so far
    steps: int = 0                             # model calls so far
    current_tool: Optional[str] = None         # while running: the tool it is calling now, else null
    stop_reason: Optional[str] = None          # why the user stopped it, when they said


class DelegationList(BaseModel):
    record_available: bool
    delegations: List[DelegationRow] = []
    total: int = 0                             # delegations the record has (not affected by `status`)
    next_before: Optional[str] = None          # pass as `before` for the next older page; null at the end


class DelegationCancelRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=_user_stops.MAX_REASON_CHARS)     # told to the models of the run


class DelegationCancelResult(BaseModel):
    lane_id: str
    parent_call_id: Optional[str] = None
    status: str = "cancelling"                 # it ends at its next check; the row turns `cancelled` and a `subagent` frame says so


class DelegationThread(BaseModel):
    delegation: DelegationRow
    steps: List[Dict[str, Any]] = []
    truncated: bool = False
    tasks: Optional[List[Dict[str, Any]]] = None     # the last checklist this delegation kept (when its run ended), or null


def _patterns(user_id: str) -> List[str]:
    from config.settings import get_user_session  # noqa: PLC0415
    return list((get_user_session(user_id) or {}).get("protected_paths") or [])


def _check_id(value: str, what: str) -> str:
    if not _SAFE_ID.match(value or ""):
        raise HTTPException(status_code=404, detail=f"{what} not found")
    return value


async def _conversation_ref(conversation_id: str, user_id: str, db) -> StreamRef:
    convo = await DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return StreamRef.conversation(user_id, convo.id, getattr(convo, "project_id", None))


async def _run_ref(name: str, run_id: str, user_id: str) -> StreamRef:
    daemon = await daemon_registry.get(user_id, name)
    if daemon is None:
        raise HTTPException(status_code=404, detail=f"Daemon '{name}' not found.")
    return StreamRef.daemon_run(user_id, daemon.id, _check_id(run_id, "Run"))


def _statuses(raw: Optional[str]) -> Optional[List[str]]:
    if not raw:
        return None
    wanted = [part.strip() for part in raw.split(",") if part.strip()]
    bad = [w for w in wanted if w not in _delegations.STATUSES]
    if bad:
        raise HTTPException(status_code=422, detail=f"Unknown status: {', '.join(bad)} (use {', '.join(_delegations.STATUSES)})")
    return wanted


async def _list(ref: StreamRef, status: Optional[str] = None, limit: int = _delegations.MAX_DELEGATIONS, before: Optional[str] = None) -> DelegationList:
    try:
        found = await asyncio.to_thread(_delegations.list_delegations, ref, statuses=_statuses(status), limit=limit, before=before)
    except _delegations.BadCursor:
        raise HTTPException(status_code=400, detail="Unknown `before`: pass the next_before of a previous page")
    return DelegationList(**found)


async def _thread(ref: StreamRef, lane_id: str, user_id: str) -> DelegationThread:
    found = await asyncio.to_thread(_delegations.read_thread, ref, _check_id(lane_id, "Delegation"), _patterns(user_id))
    if found is None:
        raise HTTPException(status_code=404, detail="Delegation not found")
    return DelegationThread(**found)


@router.get("/conversations/{conversation_id}/delegations", response_model=DelegationList)
async def conversation_delegations(conversation_id: str, status: Optional[str] = None, limit: _Limit = _delegations.MAX_DELEGATIONS,
                                   before: Optional[str] = None, auth=Depends(get_current_auth), db=Depends(_deps.get_db)):
    return await _list(await _conversation_ref(conversation_id, auth["user_id"], db), status, limit, before)


@router.post("/conversations/{conversation_id}/delegations/{lane_id}/cancel", response_model=DelegationCancelResult)
async def cancel_delegation(conversation_id: str, lane_id: str, body: Optional[DelegationCancelRequest] = None,
                            auth=Depends(get_current_auth), db=Depends(_deps.get_db)):
    """
    Stop one delegation (a subagent started by delegate_to_agent, parallel_delegate or coordinate, or a background one). It ends at its
    next check (between streamed pieces and around tool calls; a tool in flight is cancelled). The run it belongs to is not stopped.
    404: no such delegation in this conversation. 409: it is not running (finished, or cut off by a restart). The optional ``reason``
    is told to the models of the run, which also asks the user before it starts another subagent.
    """
    user_id = auth["user_id"]
    ref = await _conversation_ref(conversation_id, user_id, db)
    _check_id(lane_id, "Delegation")
    live = _dg.request_cancel(user_id, ref.conversation_id, lane_id, reason=body.reason if body is not None else None)
    if live is not None:
        return DelegationCancelResult(lane_id=lane_id, parent_call_id=live.parent_call_id)
    found = await asyncio.to_thread(_delegations.read_thread, ref, lane_id, ())
    if found is None:
        raise HTTPException(status_code=404, detail="Delegation not found")
    raise HTTPException(status_code=409, detail=f"Delegation is not running (it is {found['delegation']['status']})")


@router.get("/conversations/{conversation_id}/delegations/{lane_id}", response_model=DelegationThread)
async def conversation_delegation(conversation_id: str, lane_id: str, auth=Depends(get_current_auth), db=Depends(_deps.get_db)):
    return await _thread(await _conversation_ref(conversation_id, auth["user_id"], db), lane_id, auth["user_id"])


@router.get("/daemons/{name}/runs/{run_id}/delegations", response_model=DelegationList)
async def daemon_run_delegations(name: str, run_id: str, status: Optional[str] = None, limit: _Limit = _delegations.MAX_DELEGATIONS,
                                 before: Optional[str] = None, auth=Depends(get_current_auth)):
    return await _list(await _run_ref(name, run_id, auth["user_id"]), status, limit, before)


@router.get("/daemons/{name}/runs/{run_id}/delegations/{lane_id}", response_model=DelegationThread)
async def daemon_run_delegation(name: str, run_id: str, lane_id: str, auth=Depends(get_current_auth)):
    return await _thread(await _run_ref(name, run_id, auth["user_id"]), lane_id, auth["user_id"])
