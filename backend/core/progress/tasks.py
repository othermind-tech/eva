# core/progress/tasks.py
"""
T-04: the live checklist of a run.

One checklist for the user whichever way a run works:

  * a chat or subagent run: the model keeps its own list with the ``task_list`` tool (tools/default/task_tools.py). Each call sends
    the WHOLE list; it is checked here, kept on the execution (``execution.task_lists``, one list per agent and delegation) and pushed to the
    user's stream as a ``tasks`` event (core/types.py ``TasksChunk``);
  * a plan-and-execute run: the model has no such tool (two writers of one list drift apart); ``PlanTaskTracker`` turns the plan
    runner's step events into the same ``tasks`` event, so the client has one component and one event for both.

Nothing depends on the list. A model that ignores the tool, or sends a bad list, costs the user only the display: the checks are
lenient where they can be and refuse with a plain message the model can act on where they cannot. The list of a run belongs to
that run: it is in the record (the tool's result carries it whole), a new user message starts clean, and when the run ends every
item still open is reported as ``not_finished`` (``close_open_lists``), so a stale "in progress" never lingers on screen.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MODEL_STATUSES = ("pending", "in_progress", "done", "dropped")        # what a model may say
PLAN_STATUSES = ("failed", "skipped")                                  # what the plan runner adds
END_STATUS = "not_finished"                                            # what an open item becomes when the run ends
OPEN_STATUSES = ("pending", "in_progress")
MAX_ITEMS = 25
MAX_TITLE_CHARS = 200
DEFAULT_AGENT = "orchestrator"


class TaskListError(ValueError):
    """A list the model sent that cannot be used; the message is written for the model."""


# ---------------------------------------------------------------------------------------------------------------------
# checking what a model sends
# ---------------------------------------------------------------------------------------------------------------------

def _clean_title(raw: Any) -> str:
    text = " ".join(str(raw or "").split())
    return text[:MAX_TITLE_CHARS]


def validate(items: Any) -> List[Dict[str, Any]]:
    """
    The list a model sent, as stored: [{"id": 1, "title": "...", "status": "..."}]. Raises TaskListError (a message for the model).

    Lenient: titles are trimmed and cut, a missing status is ``pending``, an item with no title is dropped. Strict where it matters
    for the display: more than MAX_ITEMS items, a status that is not one of MODEL_STATUSES, and more than one ``in_progress``.
    """
    if items is None:
        raise TaskListError("Send the whole list as 'tasks': a list of {title, status} objects.")
    if not isinstance(items, (list, tuple)):
        raise TaskListError("'tasks' must be a list of {title, status} objects.")
    out: List[Dict[str, Any]] = []
    for raw in items:
        if isinstance(raw, str):
            raw = {"title": raw}
        if not isinstance(raw, dict):
            raise TaskListError("Each task must be an object with a 'title' and a 'status'.")
        title = _clean_title(raw.get("title"))
        if not title:
            continue
        status = str(raw.get("status") or "pending").strip().lower().replace("-", "_").replace(" ", "_")
        status = {"completed": "done", "complete": "done", "finished": "done", "todo": "pending", "doing": "in_progress",
                  "active": "in_progress", "cancelled": "dropped", "canceled": "dropped", "removed": "dropped",
                  "deleted": "dropped"}.get(status, status)
        if status not in MODEL_STATUSES:
            raise TaskListError(f"Task status '{raw.get('status')}' is not one of {', '.join(MODEL_STATUSES)}.")
        out.append({"title": title, "status": status})
    if len(out) > MAX_ITEMS:
        raise TaskListError(f"A list may have at most {MAX_ITEMS} tasks; group the small ones.")
    if sum(1 for t in out if t["status"] == "in_progress") > 1:
        raise TaskListError("Only one task may be in_progress at a time; mark the others pending or done.")
    for i, t in enumerate(out, 1):
        t["id"] = i
    return [{"id": t["id"], "title": t["title"], "status": t["status"]} for t in out]


def counts(tasks: List[Dict[str, Any]]) -> Dict[str, int]:
    c: Dict[str, int] = {"total": len(tasks)}
    for t in tasks:
        c[t["status"]] = c.get(t["status"], 0) + 1
    return c


# ---------------------------------------------------------------------------------------------------------------------
# the lists of a run and the events
# ---------------------------------------------------------------------------------------------------------------------

def agent_of(execution: Any) -> str:
    return str(getattr(execution, "caller_agent_name", None) or DEFAULT_AGENT)


def call_of(execution: Any) -> Optional[str]:
    """The id of the tool call that delegated to the agent now running (None for the main agent)."""
    return getattr(execution, "caller_call_id", None) or None


def current(execution: Any, agent: Optional[str] = None, call_id: Optional[str] = "") -> List[Dict[str, Any]]:
    """The list of the agent now running, or of ``agent`` (with ``call_id``, the delegation it belongs to; None = the main agent's)."""
    lists = getattr(execution, "task_lists", None) or {}
    key = (agent_of(execution), call_of(execution)) if agent is None else (agent, None if call_id == "" else call_id)
    return [dict(t) for t in lists.get(key, [])]


def payload(agent: str, tasks: List[Dict[str, Any]], source: str = "tool", final: bool = False,
            parent_call_id: Optional[str] = None) -> Dict[str, Any]:
    """The ``tasks`` event as the dict the shadow buffer and the stream carry (the same keys as TasksChunk)."""
    return {"type": "tasks", "agent": agent, "parent_call_id": parent_call_id, "tasks": [dict(t) for t in tasks],
            "source": source, "final": final}


async def emit(execution: Any, agent: str, tasks: List[Dict[str, Any]], source: str = "tool", final: bool = False,
               parent_call_id: Optional[str] = None) -> None:
    """Push the whole list to the run's stream. Never raises: a missing stream only means nobody sees it live."""
    shadow = getattr(execution, "shadow", None)
    if shadow is None:
        return
    try:
        await shadow.append(payload(agent, tasks, source, final, parent_call_id))
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not push the task list: %s", exc)


async def set_list(execution: Any, items: Any) -> List[Dict[str, Any]]:
    """Replace the calling agent's list with a checked one and push it. Raises TaskListError."""
    tasks = validate(items)
    agent, call_id = agent_of(execution), call_of(execution)
    lists = getattr(execution, "task_lists", None)
    if lists is None:
        lists = {}
        try:
            execution.task_lists = lists
        except Exception:  # noqa: BLE001
            pass
    lists[(agent, call_id)] = [dict(t) for t in tasks]
    await emit(execution, agent, tasks, parent_call_id=call_id)
    return tasks


def close(tasks: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], bool]:
    """The list with every open item marked not_finished, and whether anything changed."""
    changed = False
    out = []
    for t in tasks:
        t = dict(t)
        if t["status"] in OPEN_STATUSES:
            t["status"] = END_STATUS
            changed = True
        out.append(t)
    return out, changed


async def close_open_lists(execution: Any) -> None:
    """
    The run is over: every list that still has an open item gets one last event with those items as ``not_finished``, so no screen
    keeps showing work "in progress" after the run ended. Never raises.
    """
    try:
        lists = getattr(execution, "task_lists", None) or {}
        for key in list(lists):
            closed, changed = close(lists[key])
            if changed:
                lists[key] = closed
                await emit(execution, key[0], closed, final=True, parent_call_id=key[1])
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not close the task lists: %s", exc)


async def record_list(execution: Any, agent: str, parent_call_id: Optional[str], tasks: List[Dict[str, Any]], source: str = "tool") -> None:
    """Put one list, in its final state, on the conversation's (or daemon run's) record, so a reload shows the same list. Never raises."""
    if not tasks:
        return
    try:
        from core.record.context import record_event  # noqa: PLC0415
        await record_event(execution, "tasks", {"agent": agent, "parent_call_id": parent_call_id, "source": source, "final": True,
                                                "tasks": [dict(t) for t in tasks]})
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not record a task list: %s", exc)


async def finish_run(execution: Any) -> None:
    """
    The run is over, however it ended (done, failed, cancelled): every list that still has an open item is closed (open items become
    ``not_finished``, one last stream event each), and every list is put on the record in its final state. The stream of a cancelled run
    is cleared, so the record is the one source of truth that survives; the stream event is for the clients that are still connected.
    """
    await close_open_lists(execution)
    for (agent, call_id), items in list((getattr(execution, "task_lists", None) or {}).items()):
        await record_list(execution, agent, call_id, items)


# ---------------------------------------------------------------------------------------------------------------------
# the plan runner's steps as the same checklist
# ---------------------------------------------------------------------------------------------------------------------

class PlanTaskTracker:
    """
    Follows the plan runner's StepProgressChunk events and says what the checklist is after each one.

    ``feed(chunk)`` returns the new list (or None when nothing changed or there is no plan yet). The steps come from the chunk that
    carries ``plan_steps`` (the plan, or a re-plan, which holds only the steps after the failed one); statuses follow the step
    events: running/verifying -> in_progress, completed -> done, failed -> failed, skipped -> skipped. ``finish()`` closes what is
    still open (the plan ended, was cancelled or was rejected).
    """

    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []
        self.sent: Optional[List[Dict[str, Any]]] = None

    def _set(self, index: Any, status: str) -> None:
        if isinstance(index, int) and 0 <= index < len(self.items):
            self.items[index]["status"] = status

    def feed(self, chunk: Any) -> Optional[List[Dict[str, Any]]]:
        status = getattr(chunk, "step_status", None)
        steps = getattr(chunk, "plan_steps", None)
        index = getattr(chunk, "step_index", None)
        if steps and status == "planning":
            self.items = [{"id": i + 1, "title": _clean_title(s.get("title") or s.get("description") or f"Step {i + 1}"), "status": "pending"}
                          for i, s in enumerate(steps)]
        elif steps and status == "replanning" and isinstance(index, int):
            keep = self.items[: index + 1]
            new = [{"id": len(keep) + i + 1, "title": _clean_title(s.get("title") or s.get("description") or "Step"), "status": "pending"}
                   for i, s in enumerate(steps)]
            self.items = keep + new
        elif status in ("running", "verifying"):
            self._set(index, "in_progress")
        elif status == "completed":
            self._set(index, "done")
        elif status == "failed":
            self._set(index, "failed")
        elif status == "skipped":
            self._set(index, "skipped")
        elif status in ("plan_complete", "cancelled"):
            return self.finish()
        return self._changed()

    def finish(self) -> Optional[List[Dict[str, Any]]]:
        self.items, _ = close(self.items)
        return self._changed()

    def _changed(self) -> Optional[List[Dict[str, Any]]]:
        if not self.items:
            return None
        snapshot = [dict(t) for t in self.items]
        if snapshot == self.sent:
            return None
        self.sent = snapshot
        return [dict(t) for t in snapshot]
