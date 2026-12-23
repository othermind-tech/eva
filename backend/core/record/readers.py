# core/record/readers.py
"""
Messages for the code that only wants a conversation's words (the title generator, the memory extractor, the project
updater, the execution trace): from the record, oldest first, live messages only. A conversation with no record has no
messages (the old transcript tables are gone: core/record/legacy_startup.py converted them).

"""

from __future__ import annotations

from typing import Any, List, Optional

from core.record import view
from core.record.backend import StreamRef, get_backend


async def messages_for_reader(user_id: str, conversation_id: str, *, db=None) -> List[Any]:
    from core.db.models import Conversation  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415

    async def _load(session) -> List[Any]:
        convo = await session.get(Conversation, conversation_id)
        project_id: Optional[str] = getattr(convo, "project_id", None) if convo is not None else None
        ref = StreamRef.conversation(user_id, conversation_id, project_id)
        if get_backend().exists(ref):
            return view.all_messages(ref)
        return []

    if db is not None:
        return await _load(db)
    async with AsyncSessionLocal() as session:
        return await _load(session)
