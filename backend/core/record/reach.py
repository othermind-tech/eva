# core/record/reach.py
"""
TR-10: which stored conversations a run may read.

The rule, decided here on the server from the run's OWN conversation (never from anything the model passes in):

  * a conversation that is **inside a project** may read only the conversations of that project (its own included);
  * a conversation that is **outside any project** may read all of the user's conversations, projects included;
  * a conversation may always read its OWN record, because a long conversation is summarised and the summary can lose
    details the record still has;
  * daemons and subagents may not read conversations at all (a daemon runs unattended and a subagent is started by another
    run; both can be allowed later on purpose).

Everything is scoped to the user. A conversation id outside the run's reach answers exactly like one that does not exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional


class NotAllowed(Exception):
    """The run may not use the conversation tools at all (the message is shown to the model)."""


@dataclass
class Scope:
    user_id: str
    conversation_id: str                    # the run's own conversation
    project_id: Optional[str]               # its project; None = outside any project (reads everything of the user's)


@dataclass
class Reachable:
    id: str
    title: Optional[str]
    project_id: Optional[str]
    project_name: Optional[str]
    project_status: Optional[str]
    created_at: Optional[datetime]
    updated_at: Optional[datetime]
    is_current: bool

    def project_info(self) -> Optional[Dict[str, Any]]:
        if not self.project_id:
            return None
        return {"id": self.project_id, "name": self.project_name, "status": self.project_status}


async def reading_scope(db, execution: Any) -> Scope:
    """The scope of a run, from its own conversation row. Raises NotAllowed for a daemon, a subagent or a run with no context."""
    from core.db.repository import DBRepo  # noqa: PLC0415

    user_id = getattr(execution, "user_id", None)
    conversation_id = getattr(execution, "conversation_id", None)
    if not user_id or not conversation_id:
        raise NotAllowed("No conversation context is available, so stored conversations cannot be read.")
    # A daemon run is marked by its mode (core/daemons/runner.py creates it with execution_mode="daemon" and names the run
    # after the daemon); the old "daemon:" id prefix is kept as a second marker.
    if getattr(execution, "execution_mode", None) == "daemon" or str(conversation_id).startswith("daemon:"):
        raise NotAllowed("Stored conversations cannot be read from a daemon run.")
    if getattr(execution, "caller_agent_name", "orchestrator") != "orchestrator":
        raise NotAllowed("Stored conversations cannot be read from a subagent.")

    row = await DBRepo.get_conversation(db, conversation_id)
    if row is not None and row.user_id != user_id:
        raise NotAllowed("No conversation context is available, so stored conversations cannot be read.")
    project_id = getattr(row, "project_id", None) if row is not None else getattr(execution, "parent_project_id", None)
    if row is None and project_id is None:
        # A run whose conversation has no row and no project: its boundary cannot be told, so it gets none.
        raise NotAllowed("No conversation context is available, so stored conversations cannot be read.")
    return Scope(user_id=user_id, conversation_id=conversation_id, project_id=project_id)


async def _projects(db, user_id: str) -> Dict[str, Any]:
    from core.db.repository import ProjectRepo  # noqa: PLC0415
    try:
        return {p.id: p for p in await ProjectRepo.list_for_user(db, user_id)}
    except Exception:  # noqa: BLE001 — a missing name must not hide the conversations
        return {}


def _row_to_reachable(row: Any, projects: Dict[str, Any], current_id: str) -> Reachable:
    project = projects.get(row.project_id) if row.project_id else None
    return Reachable(
        id=row.id, title=row.title, project_id=row.project_id,
        project_name=getattr(project, "name", None), project_status=getattr(project, "status", None),
        created_at=row.created_at, updated_at=row.updated_at, is_current=(row.id == current_id),
    )


async def reachable(db, scope: Scope, *, project_id: Optional[str] = None, title_contains: Optional[str] = None,
                    limit: Optional[int] = None) -> List[Reachable]:
    """
    The conversations this run may read, most recently updated first. ``project_id`` narrows a run that is outside any
    project to one project; for a run inside a project it is ignored (its project is its boundary).
    """
    from core.db.repository import DBRepo  # noqa: PLC0415

    rows = await DBRepo.list_conversations_for_user(db, scope.user_id)
    if scope.project_id:
        rows = [r for r in rows if r.project_id == scope.project_id]
    elif project_id:
        rows = [r for r in rows if r.project_id == project_id]
    if title_contains and title_contains.strip():
        needle = title_contains.strip().lower()
        rows = [r for r in rows if needle in (r.title or "").lower()]
    if limit is not None:
        rows = rows[: max(0, limit)]
    projects = await _projects(db, scope.user_id)
    return [_row_to_reachable(r, projects, scope.conversation_id) for r in rows]


async def find(db, scope: Scope, conversation_id: Optional[str]) -> Optional[Reachable]:
    """One conversation this run may read, or None (unknown, someone else's, or outside the run's project: the same answer)."""
    from core.db.repository import DBRepo  # noqa: PLC0415

    target = conversation_id or scope.conversation_id
    row = await DBRepo.get_conversation(db, target)
    if row is None or row.user_id != scope.user_id:
        return None
    if scope.project_id and row.project_id != scope.project_id:
        return None
    return _row_to_reachable(row, await _projects(db, scope.user_id), scope.conversation_id)
