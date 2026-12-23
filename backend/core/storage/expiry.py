# core/storage/expiry.py
"""
The daily expiry of conversation working folders (``<workspace>/{user}/conversations/{id}/``).

Rules (2026-12-03):

  * **Age is last activity**, not just the files: the later of the newest file and the chat's last message (for a daemon's folder,
    its last run). A chat in use keeps its older files.
  * **A chat that belongs to a project is never expired.** Its files are part of the project's work, which may pause for months.
    They go when the chat is deleted, or through the storage cleaner, which asks first. (Found as a bug: a chat moved into a
    project left only a marker behind, was judged by the marker's age, and its folder under the project was deleted.)
  * **What expires goes to the trash** (core/storage/trash.py), where it stays ``CLEANUP_TRASH_DAYS`` and can be put back. A folder
    that cannot go there (too large for the trash, a file in use) stays where it is: nothing is ever removed for good here, except a
    folder with no file in it.
  * **No facts, no removal.** What is known about chats and daemons is read from the database first; if that fails, the pass fails.

Folders no chat or daemon claims (left by something deleted) expire by their files alone.
"""

from __future__ import annotations

import logging
import pathlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set, Tuple

from core.storage import trash

logger = logging.getLogger(__name__)

TRASH_KIND = "chat_files"
_MB = 1024 * 1024


@dataclass(frozen=True)
class Fact:
    """What the database knows about the owner of one working folder."""
    title: str
    last_activity: float          # epoch seconds; 0 when it has none
    in_project: bool


Facts = Dict[str, Dict[str, Fact]]          # user id -> folder name (conversation or daemon id) -> fact


def _epoch(value: Optional[datetime]) -> float:
    if value is None:
        return 0.0
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()          # stored times without a zone are UTC


async def load_facts() -> Facts:
    """Every conversation and daemon of every user: title, last activity, whether it belongs to a project."""
    from sqlalchemy import select  # noqa: PLC0415

    from core.db.models import Conversation, DaemonConfig  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415

    facts: Facts = {}
    async with AsyncSessionLocal() as db:
        rows = await db.execute(select(Conversation.user_id, Conversation.id, Conversation.title, Conversation.project_id,
                                       Conversation.updated_at, Conversation.created_at))
        for user_id, cid, title, project_id, updated_at, created_at in rows.all():
            facts.setdefault(str(user_id), {})[str(cid)] = Fact(title or "Untitled chat", max(_epoch(updated_at), _epoch(created_at)),
                                                               bool(project_id))
        rows = await db.execute(select(DaemonConfig.user_id, DaemonConfig.id, DaemonConfig.name, DaemonConfig.project_id,
                                       DaemonConfig.last_run_at))
        for user_id, did, name, project_id, last_run_at in rows.all():
            facts.setdefault(str(user_id), {})[str(did)] = Fact(f"Daemon {name}", _epoch(last_run_at), bool(project_id))
    return facts


def _trash_limits(user_id: str) -> Tuple[int, int]:
    """(largest item the trash takes, room left in this user's trash), in bytes."""
    from config.settings import CLEANUP_TRASH_MAX_ITEM_MB, CLEANUP_TRASH_MAX_TOTAL_MB  # noqa: PLC0415
    return CLEANUP_TRASH_MAX_ITEM_MB * _MB, CLEANUP_TRASH_MAX_TOTAL_MB * _MB - trash.total_bytes(user_id)


def expire_folder(user_id: str, folder: pathlib.Path, title: str, now: Optional[float] = None) -> Tuple[str, int]:
    """
    Put one expired folder away. -> (outcome, bytes): ``trashed`` | ``removed`` (it held no file) | ``kept`` (too large for the trash,
    or it could not be moved; it stays where it is). Never raises.
    """
    try:
        size, files = trash.measure(folder)
        if not files:
            trash.remove_path(folder)
            return "removed", 0
        largest, room = _trash_limits(user_id)
        if size > largest or size > room:
            logger.warning("[CLEANUP] A working folder is too large for the trash, so it was kept: user=%s conv=%s bytes=%d",
                           user_id, folder.name, size)
            return "kept", size
        trash.add(user_id, TRASH_KIND, title, [folder], {"conversation_id": folder.name, "reason": "expired"}, now)
        trash.log(user_id, "trashed", TRASH_KIND, bytes=size, files=files, note="expired", now=now)
        return "trashed", size
    except (OSError, trash.TrashError):
        logger.warning("[CLEANUP] A working folder could not be moved to the trash, so it was kept: user=%s conv=%s",
                       user_id, folder.name, exc_info=True)
        return "kept", 0


def expire_user(user_id: str, ttl_days: int, facts: Dict[str, Fact], now: Optional[float] = None) -> Dict[str, Any]:
    """One user's expired folders. -> {dirs_deleted (left the workspace), bytes_freed (moved out of it), dirs_kept}."""
    from utils.workspace import find_stale_conversation_dirs, get_user_root  # noqa: PLC0415
    from core.storage import cleaner  # noqa: PLC0415

    now = time.time() if now is None else now
    keep: Set[str] = {name for name, fact in facts.items() if fact.in_project}
    activity = {name: fact.last_activity for name, fact in facts.items()}
    out = {"dirs_deleted": 0, "bytes_freed": 0, "dirs_kept": 0}
    for name in find_stale_conversation_dirs(user_id, ttl_days, activity=activity, keep=keep):
        if cleaner.is_busy(name):
            continue
        fact = facts.get(name)
        folder = get_user_root(user_id) / "conversations" / name
        outcome, size = expire_folder(user_id, folder, fact.title if fact else "Files of a deleted chat", now)
        if outcome == "kept":
            out["dirs_kept"] += 1
            continue
        out["dirs_deleted"] += 1
        out["bytes_freed"] += size
        logger.info("[CLEANUP] Expired working folder %s: user=%s conv=%s bytes=%d", outcome, user_id, name, size)
    return out


def clear_empty_originals(entry: trash.TrashEntry) -> None:
    """
    Before expired files are put back: EVA makes an empty folder again as soon as the chat is used, which would be "something in the
    way". Only a folder with no file anywhere in it is removed.
    """
    for move in entry.moves:
        original = pathlib.Path(move["original"])
        if original.is_dir() and not original.is_symlink() and trash.measure(original)[1] == 0:
            try:
                trash.remove_path(original)
            except OSError:
                logger.info("[CLEANUP] An empty folder in the way of a restore could not be removed", exc_info=True)
