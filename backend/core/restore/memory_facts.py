# core/restore/memory_facts.py
"""
Memory facts learned in the turns a rewind removes (TR-08, decision 23).

A fact (a user fact or an agent-memory entry) records the conversation and execution it was learned in. A rewind that cuts the
conversation finds the facts whose execution is in the removed range and offers one choice, for all of them: DELETE them or
KEEP them (a fact is the user's, so keeping is a legitimate answer). The choice comes with the rewind, or from the user's
"always do this" setting (``memory_fact_rewind_choice``: ask | delete | keep); "ask" with facts to decide on and no answer is
an error the API turns into a question (``memory_choice_required``).

What is deleted is kept in the rewind's revert record, so "undo the rewind" can put the facts back.

"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import select

from core.record import view
from core.record.backend import StreamRef

logger = logging.getLogger(__name__)

MAX_FACTS = 200
CHOICES = ("delete", "keep")


def removed_execution_ids(ref: StreamRef, from_seq: int) -> Set[str]:
    ids: Set[str] = set()
    for rec in view.live_records(ref):
        if rec["seq"] < from_seq:
            continue
        for found in (rec.get("execution_id"), (rec.get("canon") or {}).get("execution_id")):
            if found:
                ids.add(str(found))
    return ids


async def facts_for(ref: StreamRef, from_seq: int, *, user_id: str) -> List[Dict[str, Any]]:
    """The facts learned in this conversation by executions of the turns from ``from_seq`` on: [{id, scope, text, snapshot}]."""
    ids = removed_execution_ids(ref, from_seq)
    if not ids or not ref.conversation_id:
        return []
    from core.db.models import AgentMemoryEntry, UserMemoryFact  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    from core.restore.undo import _AGENT_ENTRY_FIELDS, _USER_FACT_FIELDS, _row_dict  # noqa: PLC0415
    out: List[Dict[str, Any]] = []
    async with AsyncSessionLocal() as db:
        users = (await db.execute(select(UserMemoryFact).where(
            UserMemoryFact.user_id == user_id, UserMemoryFact.source_conversation_id == ref.conversation_id,
            UserMemoryFact.source_execution_id.in_(ids)).limit(MAX_FACTS))).scalars().all()
        agents = (await db.execute(select(AgentMemoryEntry).where(
            AgentMemoryEntry.user_id == user_id, AgentMemoryEntry.source_conversation_id == ref.conversation_id,
            AgentMemoryEntry.source_execution_id.in_(ids)).limit(MAX_FACTS))).scalars().all()
    for row in users:
        out.append({"id": row.id, "scope": "user", "text": (row.fact or "")[:200], "snapshot": _row_dict(row, _USER_FACT_FIELDS)})
    for row in agents:
        out.append({"id": row.id, "scope": "agent", "text": (row.content or "")[:200], "snapshot": _row_dict(row, _AGENT_ENTRY_FIELDS)})
    return out[:MAX_FACTS]


def current_setting(user_id: str) -> str:
    from config.settings import get_user_session  # noqa: PLC0415
    value = (get_user_session(user_id) or {}).get("memory_fact_rewind_choice") or "ask"
    return value if value in ("ask", *CHOICES) else "ask"


def effective_choice(user_id: str, choice: Optional[str]) -> Optional[str]:
    """The answer given with the rewind, else the user's standing choice; None means "ask"."""
    if choice in CHOICES:
        return choice
    setting = current_setting(user_id)
    return setting if setting in CHOICES else None


async def handle(ref: StreamRef, from_seq: int, *, user_id: str, choice: Optional[str]) -> Dict[str, Any]:
    """
    Decide and carry out the choice for the facts of the turns from ``from_seq`` on. Returns
    {choice, deleted: [ids], kept: n, snapshots: [...]} (snapshots only for deleted facts, for undo).
    Raises RewindError("memory_choice_required") when there are facts and nobody has said what to do with them.
    """
    from core.restore.rewind import RewindError  # noqa: PLC0415
    if choice is not None and choice not in CHOICES:
        raise RewindError("bad_memory_choice", "memory_facts must be 'delete' or 'keep'")
    facts = await facts_for(ref, from_seq, user_id=user_id)
    effective = effective_choice(user_id, choice)
    if not facts:
        return {"choice": effective, "deleted": [], "kept": 0, "snapshots": []}
    if effective is None:
        raise RewindError("memory_choice_required",
                          f"{len(facts)} memory fact(s) were learned in the turns being removed; say whether to delete or keep them")
    if effective == "keep":
        return {"choice": "keep", "deleted": [], "kept": len(facts), "snapshots": []}
    from core.db.repository import MemoryRepo  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    deleted, snapshots = [], []
    async with AsyncSessionLocal() as db:
        for fact in facts:
            try:
                ok = (await MemoryRepo.delete_user_fact(db, fact["id"], user_id)) if fact["scope"] == "user" \
                    else (await MemoryRepo.delete_agent_entry(db, fact["id"], user_id))
            except Exception:
                logger.warning("Could not delete memory fact %s during a rewind", fact["id"], exc_info=True)
                ok = False
            if ok:
                deleted.append(fact["id"])
                snapshots.append({"scope": fact["scope"], "row": fact["snapshot"]})
    return {"choice": "delete", "deleted": deleted, "kept": 0, "snapshots": snapshots}


async def restore(user_id: str, snapshots: List[Dict[str, Any]]) -> int:
    """Put back the facts a rewind deleted (undo). Returns how many came back."""
    from core.restore.undo import Ctx, UNDONE, _readd_memory  # noqa: PLC0415
    ctx = Ctx(user_id)
    back = 0
    for item in snapshots[:MAX_FACTS]:
        out = await _readd_memory(ctx, item.get("scope"), item.get("row"))
        back += 1 if out.get("status") == UNDONE else 0
    return back
