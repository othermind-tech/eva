# core/progress/user_stops.py
"""
What the user stopped during a run, and what that means for the rest of it.

Found live (2026-12-02): after the user stopped a delegation, the work was started again every time -- by the model that had delegated it,
seconds later in the same step, or by the plan's re-planner as a "retry". The user's stop was only a failed tool result, and nothing said
it overrode the request that had asked for the work. So a run now keeps its own list of stops, and three things read it:

  * the prompts (prompts/user_stops.py): the delegating model, the later steps, the step verifier, the re-planner and the closing check are
    told what was stopped, why (when the user said) and that it must not be done again;
  * the dispatcher: after a stop, a call that starts a subagent asks the user first (approval scope ``delegation``). Wording guides a model;
    this is the part that does not depend on the model;
  * the record and the delegation list, which keep the user's reason (``stop_reason``).

The list belongs to one run. Subagents of the run share it (a background one too), and it ends with the run: asking again in a later
message is a new run and nothing is held against it. Kept in memory only.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

MAX_REASON_CHARS = 500
MAX_TASK_CHARS = 200


def _one_line(text: Any, limit: int) -> str:
    """Whitespace and newlines collapsed (a reason or a task is quoted inside prompts), cut to ``limit``."""
    out = " ".join(str(text or "").split())
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def clean_reason(text: Any) -> Optional[str]:
    """The user's reason as it is kept, or None when they gave none."""
    return _one_line(text, MAX_REASON_CHARS) or None


@dataclass
class Stop:
    """One delegation the user stopped. ``key`` is its lane id (or, with no lane, the delegating call's id)."""
    key: str
    agent_name: str
    task: str = ""
    reason: Optional[str] = None


class UserStops:
    """The stops of one run, and what the user has since allowed or refused."""

    def __init__(self) -> None:
        self._items: Dict[str, Stop] = {}
        self.allowed: Set[str] = set()      # agent names the user has allowed to be started since
        self.refused: Set[str] = set()      # agent names not allowed: not asked again, not started
        self.unanswered: Set[str] = set()   # the ones among them the user never answered about (the wait ran out): not a "no"
        self.lock = asyncio.Lock()          # one question at a time (subagents running side by side may both ask)

    def add(self, *, key: str, agent_name: str, task: Any = "", reason: Any = None) -> Stop:
        """Note a stop. The same delegation noted twice is one stop; a reason given the second time is kept."""
        found = self._items.get(key)
        if found is None:
            found = self._items[key] = Stop(key=key, agent_name=agent_name, task=_one_line(task, MAX_TASK_CHARS))
            self.allowed.discard(agent_name)      # an earlier "yes" does not cover an agent the user has now stopped again
        found.reason = clean_reason(reason) or found.reason
        return found

    def get(self, key: Optional[str]) -> Optional[Stop]:
        return self._items.get(key) if key else None

    @property
    def items(self) -> List[Stop]:
        return list(self._items.values())

    def __len__(self) -> int:
        return len(self._items)


def of(execution: Any) -> Optional[UserStops]:
    """The run's list of stops, or None when nothing has asked for one."""
    found = getattr(execution, "delegation_stops", None)
    return found if isinstance(found, UserStops) else None


def ledger(execution: Any) -> Optional[UserStops]:
    """The run's list of stops, made on first use. None only when there is no run to hang it on."""
    found = of(execution)
    if found is None and execution is not None:
        found = UserStops()
        try:
            execution.delegation_stops = found
        except Exception:  # noqa: BLE001 -- an object that takes no attributes has no stops to keep
            return None
    return found


def count(execution: Any) -> int:
    found = of(execution)
    return len(found) if found is not None else 0


def share(parent: Any, child: Any) -> None:
    """A subagent with an execution of its own (a background one) keeps to the same stops as the run that started it."""
    found = ledger(parent)
    if found is not None and child is not None and child is not parent:
        child.delegation_stops = found


def names_in_call(tool_name: str, arguments: Optional[Dict[str, Any]]) -> Set[str]:
    """
    The agents a delegating call would start. A call that plans its own agents (coordinate) names none in advance: it counts under the
    tool's own name, and an approval of it is not remembered.
    """
    arguments = arguments or {}
    name = arguments.get("agent_name")
    if isinstance(name, str) and name:
        return {name}
    names = {t.get("agent_name") for t in (arguments.get("tasks") or []) if isinstance(t, dict) and t.get("agent_name")}
    return set(names) or {tool_name}


def question(stops: UserStops) -> str:
    """What the approval prompt says: what was stopped, why, and what this would do."""
    seen: List[str] = []
    for stop in stops.items:
        text = f"'{stop.agent_name}'" + (f' (your reason: "{stop.reason}")' if stop.reason else "")
        if text not in seen:
            seen.append(text)
    return (f"You stopped {', '.join(seen)} earlier in this run. This would start a subagent. "
            "Rejecting does not stop the run: it carries on without it.")


def refusal(tool_name: str, why: str) -> str:
    """
    What the model is told when the call is not allowed. ``why``: said_no | no_answer (asked just now), refused | unanswered (already
    asked earlier in this run) or daemon. A "no" and a wait that ran out are told apart, so the model can tell the user which it was.
    """
    asked = "the user was asked whether to start it, because they had stopped a delegation earlier in this run,"
    reasons = {
        "said_no": f"{asked} and said no",
        "no_answer": f"{asked} and nobody answered in time (the user did not say no)",
        "refused": "the user already said no to this after stopping a delegation in this run",
        "unanswered": ("the user was already asked about this in this run and did not answer in time, so they are not asked again "
                       "(they did not say no)"),
        "daemon": "the user stopped a delegation in this run, so starting another needs their approval, which an unattended run cannot get",
    }
    return (f"{tool_name} was not run: {reasons[why]}. Do not try again, with this or another agent, and do not do the stopped work "
            "yourself. Carry on with what does not depend on it and say in your answer what is left undone.")
