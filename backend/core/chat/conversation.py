# core/chat/conversation.py
"""
Which conversation a message belongs to: the one it names (owned by the user), or a new one (in an active project, if any).
"""

from __future__ import annotations

from logging import getLogger

from core.chat.errors import ChatRejected
from core.chat.guards import ensure_project_accepts_new_conversation
from core.db.repository import DBRepo
from core.record.legacy_startup import is_unconverted

logger = getLogger(__name__)


async def resolve_conversation(db, *, conversation_id, project_id, user_id: str, session_id: str):
    """
    An existing conversation must belong to the user. A foreign or unknown id is the same 400 (EVA does not say which), so it
    cannot be used to find out whether another user's conversation exists. A new conversation may be linked to a project only
    if the project accepts one (ensure_project_accepts_new_conversation).
    """
    if conversation_id:
        conv = await DBRepo.get_conversation(db, conversation_id)
        if conv is None or conv.user_id != user_id:
            logger.warning("Invalid conversation access attempt",
                           extra={"conversation_id": conversation_id, "user_id": user_id})
            raise ChatRejected(400, "Invalid conversation_id")
        return conv

    if project_id:
        await ensure_project_accepts_new_conversation(db, project_id, user_id)
    return await DBRepo.create_conversation(db, user_id=user_id, session_id=session_id, project_id=project_id or None)


def ensure_conversation_has_a_record(conversation_id: str, *, existing: bool) -> None:
    """
    TR-07: the record IS the transcript. A conversation that failed the conversion at start (core/record/legacy_startup.py)
    has no record and must not get one by accident: a message here would start a second, empty history.
    """
    if existing and is_unconverted(conversation_id):
        raise ChatRejected(
            409,
            # The frontend recognises this 409 by the phrase "before the conversation record existed" (lib/errors.ts): keep
            # it, so the "Start a new conversation" card still appears and there is no Retry.
            "This conversation was created before the conversation record existed and could not be converted "
            "when EVA started, so it cannot be continued yet. Its messages are kept in the database backup. "
            "Start a new conversation.",
        )
