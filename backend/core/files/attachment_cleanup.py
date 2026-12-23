# core/files/attachment_cleanup.py
"""
DB-05: what happens to the user's library files when a conversation is deleted.

An upload goes into the user's file library (`attachments`); a conversation only LINKS to it (`conversation_attachments`).
Deleting a conversation removes its links and, until now, always left the file behind. This module decides, for one
conversation or for all of them, which library files only the deleted conversations use, and removes the ones the user chose.

* A library file is **removable** when no conversation outside the deleted set links to it. A file that another conversation
  also uses (a fork copies the links) is **shared** and is never removed here, whatever was asked.
* The user's answer is the list of attachment ids in the delete request. With no list, the standing choice decides
  (``attachment_delete_choice``: "ask" and "keep" keep every file, "delete" removes every removable one). "ask" can only keep:
  asking is the dialog's job, and the automatic paths have nobody to ask.
* Every file is checked again after the conversation is gone (no link left anywhere, owned by this user), so a stale preview
  can never delete a file that is still in use.

Any path that clears conversations on its own (there is none today) should call ``files_to_remove`` and ``delete_library_files``
so that it honours the same setting.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, asdict
from typing import Dict, Iterable, List, Optional, Sequence, Set

from sqlalchemy import distinct, func, select

from core.db.models import Attachment, ConversationAttachment

logger = logging.getLogger(__name__)

FILE_LINK_TYPES = ("file", "image")          # the other link types point at conversations and executions, not files


@dataclass
class LibraryFile:
    attachment_id: str
    filename: Optional[str]
    attachment_type: str
    size_bytes: Optional[int]
    project_id: Optional[str]
    shared: bool                              # another conversation (outside the deleted set) links to it too
    other_conversations: int

    def as_dict(self) -> dict:
        return asdict(self)


async def library_files_of(db, user_id: str, conversation_ids: Optional[Sequence[str]]) -> List[LibraryFile]:
    """The library files linked from the given conversations (None = every conversation of the user), oldest upload first."""
    ids = list(conversation_ids) if conversation_ids is not None else None
    if ids is not None and not ids:
        return []
    stmt = select(distinct(ConversationAttachment.attachment_id)).where(
        ConversationAttachment.user_id == user_id,
        ConversationAttachment.attachment_type.in_(FILE_LINK_TYPES),
        ConversationAttachment.attachment_id.isnot(None),
    )
    if ids is not None:
        stmt = stmt.where(ConversationAttachment.conversation_id.in_(ids))
    linked = [row[0] for row in (await db.execute(stmt)).all()]
    if not linked:
        return []

    others: Dict[str, int] = {}
    if ids is not None:
        count_stmt = (
            select(ConversationAttachment.attachment_id, func.count(distinct(ConversationAttachment.conversation_id)))
            .where(ConversationAttachment.attachment_id.in_(linked), ConversationAttachment.conversation_id.notin_(ids))
            .group_by(ConversationAttachment.attachment_id)
        )
        others = {aid: n for aid, n in (await db.execute(count_stmt)).all()}

    rows = (await db.execute(
        select(Attachment).where(Attachment.id.in_(linked), Attachment.user_id == user_id).order_by(Attachment.created_at.asc())
    )).scalars().all()                         # a link to a file that is already gone has no row: nothing to offer
    return [LibraryFile(attachment_id=a.id, filename=a.filename, attachment_type=a.attachment_type, size_bytes=a.size_bytes,
                        project_id=a.project_id, shared=others.get(a.id, 0) > 0, other_conversations=others.get(a.id, 0))
            for a in rows]


def current_choice(user_id: str) -> str:
    from config.settings import get_user_session  # noqa: PLC0415
    value = (get_user_session(user_id) or {}).get("attachment_delete_choice") or "ask"
    return value if value in ("ask", "delete", "keep") else "ask"


def files_to_remove(user_id: str, candidates: Iterable[LibraryFile], chosen_ids: Optional[Iterable[str]]) -> List[str]:
    """Which candidate files to remove: the user's list when given (shared files are never removable), else the standing choice."""
    removable = [c.attachment_id for c in candidates if not c.shared]
    if chosen_ids is not None:
        wanted: Set[str] = set(chosen_ids)
        return [i for i in removable if i in wanted]
    return removable if current_choice(user_id) == "delete" else []


async def delete_library_files(db, user_id: str, attachment_ids: Iterable[str]) -> int:
    """Remove the files (blob and row) that are still the user's and that nothing links to. Returns how many went."""
    from core.db.repository import AttachmentRepo  # noqa: PLC0415
    from utils.blob_store import delete_file_blob  # noqa: PLC0415
    deleted = 0
    for attachment_id in attachment_ids:
        att = await db.get(Attachment, attachment_id)
        if att is None or att.user_id != user_id:
            continue
        still_linked = (await db.execute(
            select(func.count()).select_from(ConversationAttachment).where(ConversationAttachment.attachment_id == attachment_id)
        )).scalar()
        if still_linked:
            logger.info("[DB-05] library file %s kept: %d conversation link(s) remain", attachment_id, still_linked)
            continue
        try:
            if att.blob_path:
                await asyncio.to_thread(delete_file_blob, user_id, att.blob_path, att.project_id)
            await AttachmentRepo.delete(db, attachment_id)
            deleted += 1
        except Exception:
            logger.warning("[DB-05] could not delete library file %s", attachment_id, exc_info=True)
    return deleted
