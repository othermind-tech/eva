# core/progress/delegation.py
"""
What a delegation tells the client and what is kept of it (G-003, T-04, 2026-12-02).

A subagent run (``delegate_to_agent``, ``parallel_delegate``, ``coordinate``) has three audiences:

  * the live stream: ``subagent`` frames. ``started`` now says which model it runs on and what it is for (``provider``, ``model``,
    ``description``, ``started_at``), and where it sits (``depth``, ``parent_delegation``: the call id of the delegation that started
    this one, null for a delegation made by the main agent), so a client can draw a row and a tree. ``completed`` and ``failed`` say how
    long it took and how many tokens it used (``duration_ms``, ``tokens``);
  * the record: the subagent's lane (its own folder in the conversation's or the daemon run's record) starts with a ``delegation``
    event (the same facts as ``started``) and ends with one (status, duration, tokens, the answer), so the thread can be read back after
    a reload (core/record/delegations.py);
  * a limit: a subagent may delegate again, but not without end. ``MAX_DEPTH`` (EVA_MAX_SUBAGENT_DEPTH, default 3, the number of levels
    below the main agent) refuses a delegation made at that depth with a message the model can act on.

Nothing here raises into a run: a failed write only means the thread is not kept.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from config import settings
from core.progress import user_stops as _user_stops

logger = logging.getLogger(__name__)

MAX_DEPTH: int = int(getattr(settings, "MAX_SUBAGENT_DEPTH", 3))
MAX_FINAL_TEXT_CHARS = 4000


def depth_of(execution: Any) -> int:
    """How many levels below the main agent the code running with this execution is (the main agent is 0)."""
    try:
        return max(0, int(getattr(execution, "delegation_depth", 0) or 0))
    except (TypeError, ValueError):
        return 0


def outer_call(execution: Any) -> Optional[str]:
    """The call id of the delegation this code runs inside (None for the main agent)."""
    return getattr(execution, "caller_call_id", None) or None


def depth_refusal(execution: Any, tool_name: str) -> Optional[str]:
    """A message for the model when this agent may not delegate any deeper, else None."""
    depth = depth_of(execution)
    if depth >= MAX_DEPTH:
        return (f"{tool_name} was not run: this agent is already {depth} level(s) below the main agent, the most EVA allows "
                f"(EVA_MAX_SUBAGENT_DEPTH={MAX_DEPTH}). Do the work yourself, or finish with what you have.")
    return None


def started_fields(*, provider: Optional[str], model: Optional[str], description: Optional[str], parent_delegation: Optional[str],
                   depth: int, background: bool = False, execution_id: Optional[str] = None) -> Dict[str, Any]:
    """
    The facts a ``started`` frame (and the lane's opening record) carries. ``background`` says the delegation outlives the run that
    started it; ``execution_id`` is then its own execution's id (what ``/events/stream`` and ``POST /executions/{id}/cancel`` use), else null.
    """
    return {"provider": provider, "model": model, "description": (description or None), "started_at": round(time.time(), 3),
            "parent_delegation": parent_delegation, "depth": depth, "background": bool(background), "execution_id": execution_id}


class Usage:
    """Token counts of one subagent run, summed from the usage chunks of its model calls."""

    def __init__(self) -> None:
        self.prompt = 0
        self.completion = 0

    def add(self, chunk: Any) -> None:
        try:
            self.prompt += int(getattr(chunk, "prompt_tokens", 0) or 0)
            self.completion += int(getattr(chunk, "completion_tokens", 0) or 0)
        except (TypeError, ValueError):
            pass

    def as_dict(self) -> Dict[str, int]:
        return {"prompt": self.prompt, "completion": self.completion}


def finished_fields(*, provider: Optional[str], model: Optional[str], started_monotonic: float, usage: Usage,
                    status: Optional[str] = None) -> Dict[str, Any]:
    """The facts a ``completed`` or ``failed`` frame (and the lane's closing record) carry. ``status``: completed | failed | cancelled."""
    out = {"provider": provider, "model": model, "duration_ms": int((time.monotonic() - started_monotonic) * 1000), "tokens": usage.as_dict()}
    if status:
        out["status"] = status
    return out


def outcome(*, success: bool, cancelled: bool) -> str:
    """How a delegation ended: a stop by the user wins over everything else (the engine ends quietly when stopped)."""
    return "cancelled" if cancelled else ("completed" if success else "failed")


STOPPED_MESSAGE = "Stopped by the user before it finished."


# ---------------------------------------------------------------------------------------------------------------------------------
# Stopping one delegation (2026-12-02)
# ---------------------------------------------------------------------------------------------------------------------------------

class Token:
    """
    The cancel token of one delegation: cancelled when its own flag is set (``POST /conversations/{id}/delegations/{lane}/cancel``) or
    when any token it was built on is cancelled (a delegation inside a run follows the run's stop; a background one is built on its own
    execution's token only, because it outlives the run that started it). The engine only reads ``.cancelled``.
    """

    def __init__(self, *parents: Any) -> None:
        self._own = False
        self._parents = [p for p in parents if p is not None]

    @property
    def cancelled(self) -> bool:
        return self._own or any(getattr(p, "cancelled", False) is True for p in self._parents)

    @cancelled.setter
    def cancelled(self, value: bool) -> None:
        self._own = bool(value)


class Live:
    """A delegation that is running now, in this process: who owns it, where it is in the record, and the token that stops it."""

    def __init__(self, *, user_id: str, conversation_id: str, lane_id: str, parent_call_id: Optional[str], agent_name: str,
                 token: Token, execution_id: Optional[str] = None, task: str = "", stops: Any = None) -> None:
        self.user_id, self.conversation_id, self.lane_id = user_id, conversation_id, lane_id
        self.parent_call_id, self.agent_name, self.token, self.execution_id = parent_call_id, agent_name, token, execution_id
        self.task, self.stops = task, stops          # what it was asked to do, and the run's list of stops


_LIVE: Dict[tuple, Live] = {}


def lane_id_of(lane: Any) -> Optional[str]:
    """The id of a delegation's lane in the record (what the stop call and the list rows call ``lane_id``), None when it has no lane."""
    try:
        return lane.ref.lane_id
    except AttributeError:
        return None


def register(execution: Any, lane: Any, *, parent_call_id: Optional[str], agent_name: str, token: Token,
             execution_id: Optional[str] = None, task: str = "") -> Optional[Live]:
    """Note that a delegation is running (None when it has no lane in the record: there is then nothing to address it by)."""
    try:
        lane_id = lane.ref.lane_id
        live = Live(user_id=execution.user_id, conversation_id=execution.conversation_id, lane_id=lane_id, parent_call_id=parent_call_id,
                    agent_name=agent_name, token=token, execution_id=execution_id, task=task, stops=_user_stops.ledger(execution))
    except Exception:  # noqa: BLE001
        return None
    _LIVE[(live.user_id, live.conversation_id, lane_id)] = live
    return live


def unregister(live: Optional[Live]) -> None:
    if live is not None:
        _LIVE.pop((live.user_id, live.conversation_id, live.lane_id), None)


def live_lanes(user_id: str, conversation_id: str) -> Dict[str, Live]:
    """The delegations of this conversation (or, for a daemon run, the daemon id) running now, by lane id."""
    return {k[2]: v for k, v in list(_LIVE.items()) if k[0] == user_id and k[1] == conversation_id}


def request_cancel(user_id: str, conversation_id: str, lane_id: str, reason: Optional[str] = None) -> Optional[Live]:
    """
    Stop one delegation (it ends at its next check). None when no such delegation is running for this owner. The stop and the user's
    reason are noted on the run's list at once, so whatever the run does next (even before this delegation has ended) knows about it.
    """
    live = _LIVE.get((user_id, conversation_id, lane_id))
    if live is not None:
        live.token.cancelled = True
        if live.stops is not None:
            live.stops.add(key=lane_id, agent_name=live.agent_name, task=live.task, reason=reason)
    return live


async def record(lane: Any, phase: str, info: Dict[str, Any]) -> None:
    """Put the opening or closing ``delegation`` event on the subagent's lane. Never raises."""
    if lane is None:
        return
    try:
        canon = dict(info)
        if isinstance(canon.get("final_text"), str):
            canon["final_text"] = canon["final_text"][:MAX_FINAL_TEXT_CHARS]
        await lane.event("delegation", {"phase": phase, **canon})
    except Exception:  # noqa: BLE001
        logger.debug("Could not record a delegation %s", phase, exc_info=True)
