# core/storage/cleaner_run.py
"""
P-21: the manual cleaner: doing what the user selected, the trash, and the purge.

``run`` never trusts a preview: it scans again (core/storage/cleaner.py) and acts only on the items that are still there, still
old enough, still not in use and still named by the selection. For each item it either moves it to the trash (recoverable for a
while: core/storage/trash.py) or deletes it at once, by the rule in ``cleaner.item_action``: what rebuilds itself and anything
over ``CLEANUP_TRASH_MAX_ITEM_MB`` goes at once, and so does what would not fit in the user's trash
(``CLEANUP_TRASH_MAX_TOTAL_MB``). One item failing never stops the others; every outcome is reported in plain words (no path), and
a line of it goes to the cleaner's own log.

A chat that goes to the trash takes its record, its working folders and its row with it; restoring it puts the folders back and
the row again (what it does not bring back: the library links of the chat, its saved plans and scheduled wakeups, and the detail
of its runs, whose cost stays in the permanent totals).
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from core.storage import cleaner, expiry, trash
from core.storage.cleaner import (COMPACT, DELETE, TRASH, ConvInfo, Finding, Item, Roots)

logger = logging.getLogger(__name__)
_MB = 1024 * 1024

PATH_KINDS = {cleaner.CONVERSATION_LEFTOVERS, cleaner.DAEMON_LEFTOVERS, cleaner.LIBRARY_LEFTOVERS, cleaner.PROJECT_LEFTOVERS,
              cleaner.USER_LEFTOVERS, cleaner.TEMP_LEFTOVERS}

REASONS = {
    "in_use": "A chat is running right now, so it was left alone.",
    "changed_recently": "It changed in the last hour, so it was left alone.",
    "gone": "It was already gone.",
    "outside": "It is not in a place EVA manages, so it was left alone.",
    "linked": "A chat still uses it, so it was left alone.",
    "busy": "The database is in use. Try again when nothing is running.",
    "disk_space": "There is not enough free disk space to compact the database.",
    "not_sqlite": "This EVA does not use a database file that can be compacted.",
    "trash_full": "The trash was full, so this was deleted instead of moved.",
    "failed": "It could not be removed (a file may be in use).",
    "move_failed": "It could not be moved to the trash, so nothing was changed.",
    "unexpected": "Something went wrong, so it was left as it was.",
}


class AlreadyRunning(Exception):
    """A cleanup of this user is in progress."""


@dataclass
class ItemResult:
    kind: str
    item_id: str
    title: str
    outcome: str                       # trashed | deleted | compacted | skipped | failed
    bytes: int = 0
    reason: str = ""                   # a key of REASONS (or empty)

    @property
    def message(self) -> str:
        return REASONS.get(self.reason, "")


@dataclass
class RunReport:
    results: List[ItemResult] = field(default_factory=list)
    truncated: bool = False

    def count(self, outcome: str) -> int:
        return sum(1 for r in self.results if r.outcome == outcome)

    def bytes_of(self, *outcomes: str) -> int:
        return sum(r.bytes for r in self.results if r.outcome in outcomes)


_locks: Dict[str, asyncio.Lock] = {}


def _lock_for(user_id: str) -> asyncio.Lock:
    return _locks.setdefault(str(user_id), asyncio.Lock())


def allowed_roots(roots: Roots) -> List[pathlib.Path]:
    out = [roots.workspace, roots.transcripts]
    if roots.database_dir is not None:
        out.append(roots.database_dir)
    return out


def _newest_change(path: pathlib.Path) -> float:
    from core.storage import usage  # noqa: PLC0415
    try:
        if path.is_file():
            return path.stat().st_mtime
        m = usage.measure_tree(path, usage.Budget(max_entries=50_000_000, max_seconds=3600))
        return m.newest or path.stat().st_mtime
    except OSError:
        return 0.0


# ---------------------------------------------------------------------------------------------------------------------
# one item
# ---------------------------------------------------------------------------------------------------------------------

@dataclass
class _State:
    user_id: str
    roots: Roots
    now: float
    min_age_s: float
    trash_used: int
    trash_cap: int
    max_item_mb: int


def _decide(state: _State, kind: str, size: int) -> tuple:
    """(``trash`` | ``delete``, reason): the item's own rule, and the trash's room."""
    action = cleaner.item_action(kind, size, state.max_item_mb)
    if action == TRASH and state.trash_used + size > state.trash_cap:
        return DELETE, "trash_full"
    return action, ""


async def _apply_path(state: _State, finding: Finding, item: Item) -> ItemResult:
    path = item.path
    title = item.label or finding.title
    if path is None or not (path.exists() or path.is_symlink()):
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "gone")
    if not trash._inside(path, allowed_roots(state.roots)):
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "outside")
    newest = await asyncio.to_thread(_newest_change, path)
    if state.now - newest < state.min_age_s:
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "changed_recently")
    size, _files = await asyncio.to_thread(trash.measure, path)
    action, why = _decide(state, finding.kind, size)
    if action == TRASH:
        try:
            await asyncio.to_thread(trash.add, state.user_id, finding.kind, title, [path], None, state.now)
        except trash.TrashError:
            return ItemResult(finding.kind, item.id, title, "failed", 0, "move_failed")
        state.trash_used += size
        return ItemResult(finding.kind, item.id, title, "trashed", size)
    try:
        await asyncio.to_thread(trash.remove_path, path)
    except OSError:
        return ItemResult(finding.kind, item.id, title, "failed", 0, "failed")
    return ItemResult(finding.kind, item.id, title, "deleted", size, why)


async def _apply_index(state: _State, finding: Finding, item: Item) -> ItemResult:
    ref = item.ref or {}
    n = await asyncio.to_thread(cleaner.delete_vector_group, state.user_id, ref.get("project_id"), ref.get("filename", ""))
    return ItemResult(finding.kind, item.id, item.label, "deleted" if n else "skipped", item.bytes if n else 0, "" if n else "gone")


async def _apply_library_missing(state: _State, finding: Finding, item: Item) -> ItemResult:
    from sqlalchemy import func, select  # noqa: PLC0415
    from core.db.models import Attachment, ConversationAttachment  # noqa: PLC0415
    from core.db.repository import AttachmentRepo  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    aid = (item.ref or {}).get("attachment_id")
    async with AsyncSessionLocal() as db:
        att = await db.get(Attachment, aid)
        if att is None or att.user_id != state.user_id:
            return ItemResult(finding.kind, item.id, item.label, "skipped", 0, "gone")
        linked = (await db.execute(select(func.count()).select_from(ConversationAttachment).where(ConversationAttachment.attachment_id == aid))).scalar()
        if linked:
            return ItemResult(finding.kind, item.id, item.label, "skipped", 0, "linked")
        base = state.roots.workspace / state.user_id
        base = (base / "projects" / att.project_id / "files") if att.project_id else (base / "files")
        if att.blob_path and (base / att.blob_path).exists():
            return ItemResult(finding.kind, item.id, item.label, "skipped", 0, "gone")      # the file is back: nothing to fix
        await AttachmentRepo.delete(db, aid)
    return ItemResult(finding.kind, item.id, item.label, "deleted", 0)


async def _delete_chat_rows(chat_id: str) -> None:
    from core.db.repository import DBRepo  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    async with AsyncSessionLocal() as db:
        await DBRepo.delete_conversation_and_children(db, chat_id)


def _release(user_id: str, chat_id: str) -> None:
    from core.record import layout  # noqa: PLC0415
    layout.release_conversation(user_id, chat_id)


async def _apply_chat(state: _State, finding: Finding, item: Item) -> ItemResult:
    from core.db.models import Conversation  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    ref = item.ref or {}
    cid, title = ref.get("conversation_id", ""), item.label
    if cleaner.is_busy(cid):
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "in_use")
    async with AsyncSessionLocal() as db:
        row = await db.get(Conversation, cid)
        if row is None or row.user_id != state.user_id:
            return ItemResult(finding.kind, item.id, title, "skipped", 0, "gone")
        snapshot = {"id": row.id, "title": row.title, "project_id": row.project_id, "system_prompt": row.system_prompt,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None}
    records, scratch = cleaner._chat_places(state.roots, state.user_id, ConvInfo(cid, title, ref.get("project_id"), 0.0, 0.0))
    sources = records + scratch
    sizes = [await asyncio.to_thread(trash.measure, p) for p in sources]
    size = sum(s[0] for s in sizes)
    action, why = _decide(state, finding.kind, size)
    await asyncio.to_thread(_release, state.user_id, cid)                 # let go of open record files first (Windows keeps them)
    if action == TRASH:
        try:
            entry = await asyncio.to_thread(lambda: trash.add(state.user_id, "conversation", title or "Untitled chat", sources,
                                                              {"conversation": snapshot}, state.now, None, True))
        except trash.TrashError:
            return ItemResult(finding.kind, item.id, title, "failed", 0, "move_failed")
        try:
            await _delete_chat_rows(cid)
        except Exception:  # noqa: BLE001 -- the rows could not go: put the files back so nothing is half done
            logger.warning("Cleanup: the rows of a chat could not be removed; its files are put back", exc_info=True)
            try:
                await asyncio.to_thread(trash.restore, state.user_id, entry.id, allowed_roots(state.roots))
            except trash.TrashError:
                logger.error("Cleanup: a chat's files could not be put back after its rows failed to go; they are in the trash", exc_info=True)
            return ItemResult(finding.kind, item.id, title, "failed", 0, "unexpected")
        state.trash_used += size
        return ItemResult(finding.kind, item.id, title, "trashed", size)
    # at once: the rows first (a failure there leaves everything as it was), then the folders
    try:
        await _delete_chat_rows(cid)
    except Exception:  # noqa: BLE001
        logger.warning("Cleanup: the rows of a chat could not be removed", exc_info=True)
        return ItemResult(finding.kind, item.id, title, "failed", 0, "unexpected")
    errors = 0
    for p in sources:
        try:
            await asyncio.to_thread(trash.remove_path, p)
        except OSError:
            errors += 1
    return ItemResult(finding.kind, item.id, title, "deleted" if not errors else "failed", size, why if not errors else "failed")


async def _apply_chat_files(state: _State, finding: Finding, item: Item) -> ItemResult:
    from core.storage import clear  # noqa: PLC0415
    ref = item.ref or {}
    cid, title = ref.get("conversation_id", ""), item.label
    if cleaner.is_busy(cid):
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "in_use")
    dirs = [pathlib.Path(d) for d in ref.get("dirs", [])]
    dirs = [d for d in dirs if d.is_dir()]
    if not dirs:
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "gone")
    if any(not trash._inside(d, allowed_roots(state.roots)) for d in dirs):
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "outside")
    freed, errors = 0, 0
    if finding.kind == cleaner.SCRATCH_FILES:
        b, _f, errs = await asyncio.to_thread(clear.clear_scratch, dirs)
        freed, errors = freed + b, errors + len(errs)
    else:
        for d in dirs:
            b, _f, errs = await asyncio.to_thread(clear.clear_restore_points, d)
            freed, errors = freed + b, errors + len(errs)
    return ItemResult(finding.kind, item.id, title, "deleted" if not errors else "failed", freed, "" if not errors else "failed")


async def _apply_database(state: _State, finding: Finding, item: Item) -> ItemResult:
    import sqlite3  # noqa: PLC0415
    from core.execution import execution_registry  # noqa: PLC0415
    from core.storage import disk_guard  # noqa: PLC0415
    db = state.roots.database_file
    title = item.label
    if db is None or not db.is_file():
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "not_sqlite")
    if execution_registry.list_running_for_user(state.user_id):
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "in_use")
    before = db.stat().st_size
    free = disk_guard.usage(str(db.parent))
    if free is not None and free["free_bytes"] < before * 1.2:
        return ItemResult(finding.kind, item.id, title, "skipped", 0, "disk_space")

    def vacuum() -> None:
        con = sqlite3.connect(str(db), timeout=30, isolation_level=None)
        try:
            con.execute("VACUUM")
        finally:
            con.close()
    try:
        await asyncio.to_thread(vacuum)
    except sqlite3.Error:
        logger.info("Cleanup: the database could not be compacted (in use)", exc_info=True)
        return ItemResult(finding.kind, item.id, title, "failed", 0, "busy")
    return ItemResult(finding.kind, item.id, title, "compacted", max(before - db.stat().st_size, 0))


async def _apply(state: _State, finding: Finding, item: Item) -> ItemResult:
    kind = finding.kind
    try:
        if kind in PATH_KINDS:
            return await _apply_path(state, finding, item)
        if kind == cleaner.INDEX_LEFTOVERS:
            return await _apply_index(state, finding, item)
        if kind == cleaner.LIBRARY_MISSING:
            return await _apply_library_missing(state, finding, item)
        if kind in cleaner.CONVERSATION_KINDS:
            return await _apply_chat(state, finding, item)
        if kind in (cleaner.SCRATCH_FILES, cleaner.RESTORE_POINTS):
            return await _apply_chat_files(state, finding, item)
        if kind == cleaner.DATABASE_SPACE:
            return await _apply_database(state, finding, item)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- one item failing never stops the others
        logger.warning("Cleanup: %s item could not be processed", kind, exc_info=True)
        return ItemResult(kind, item.id, item.label, "failed", 0, "unexpected")
    return ItemResult(kind, item.id, item.label, "skipped", 0, "unexpected")


# ---------------------------------------------------------------------------------------------------------------------
# the run
# ---------------------------------------------------------------------------------------------------------------------

async def run(user_id: str, selections: Dict[str, Optional[Iterable[str]]], roots: Optional[Roots] = None,
              now: Optional[float] = None, known: Optional[cleaner.Known] = None) -> RunReport:
    """
    Do what the user selected: ``selections`` is {kind: item ids, or None for every item of the kind}. The scan is made again
    here. Raises AlreadyRunning when this user already has a cleanup in progress.
    """
    from config.settings import CLEANUP_MIN_AGE_MINUTES, CLEANUP_TRASH_MAX_ITEM_MB, CLEANUP_TRASH_MAX_TOTAL_MB  # noqa: PLC0415
    roots = roots or Roots.from_settings()
    now = time.time() if now is None else now
    lock = _lock_for(user_id)
    if lock.locked():
        raise AlreadyRunning()
    async with lock:
        wanted = {k: (None if ids is None else set(ids)) for k, ids in selections.items()}
        findings, truncated = await cleaner.scan(user_id, roots=roots, now=now, kinds=list(wanted), known=known)
        state = _State(str(user_id), roots, now, CLEANUP_MIN_AGE_MINUTES * 60, await asyncio.to_thread(trash.total_bytes, str(user_id)),
                       CLEANUP_TRASH_MAX_TOTAL_MB * _MB, CLEANUP_TRASH_MAX_ITEM_MB)
        report = RunReport(truncated=truncated)
        seen: Dict[str, Set[str]] = {k: set() for k in wanted}
        for finding in findings:
            ids = wanted.get(finding.kind)
            for item in finding.items:
                if ids is not None and item.id not in ids:
                    continue
                seen[finding.kind].add(item.id)
                result = await _apply(state, finding, item)
                report.results.append(result)
                await asyncio.to_thread(trash.log, user_id, result.outcome, result.kind, bytes=result.bytes, ok=result.outcome != "failed",
                                        note=result.reason)
        for kind, ids in wanted.items():
            for missing in sorted((ids or set()) - seen[kind]):
                report.results.append(ItemResult(kind, missing, "", "skipped", 0, "gone"))
        return report


# ---------------------------------------------------------------------------------------------------------------------
# the trash: restore (a chat also needs its row back), remove, empty, purge
# ---------------------------------------------------------------------------------------------------------------------

def _parse(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


async def restore_item(user_id: str, item_id: str, roots: Optional[Roots] = None) -> trash.TrashEntry:
    """Put an item back. A chat gets its row back first and loses it again if its folders cannot be put back."""
    from core.db.models import Conversation  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    roots = roots or Roots.from_settings()
    entry = await asyncio.to_thread(trash.get, user_id, item_id)
    chat = entry.extra.get("conversation") if entry.kind == "conversation" else None
    row_made = False
    if chat:
        async with AsyncSessionLocal() as db:
            if await db.get(Conversation, chat["id"]) is not None:
                raise trash.Conflict("A chat with this identity already exists, so it was not put back.")
            db.add(Conversation(id=chat["id"], user_id=entry.user_id, title=chat.get("title"), project_id=chat.get("project_id"),
                                system_prompt=chat.get("system_prompt"), created_at=_parse(chat.get("created_at")),
                                updated_at=_parse(chat.get("updated_at"))))
            # P-29: a removed child's own task cards come back with it, so the chats started from them are its children again (its
            # link to its parent is the parent's card, which stayed)
            from core.children import cards_from_snapshot  # noqa: PLC0415
            for card in await cards_from_snapshot(db, entry.user_id, entry.extra.get("task_cards") or []):
                db.add(card)
            await db.commit()
            row_made = True
    if entry.kind == expiry.TRASH_KIND:        # EVA makes an empty folder again when the chat is used: that is not in the way
        await asyncio.to_thread(expiry.clear_empty_originals, entry)
    places = allowed_roots(roots)
    if entry.kind in ("scratch", "conversation"):   # P-27: a chat's scratch may come from a project folder of the user's own (outside
        from core import scratch as _scratch  # noqa: PLC0415                        EVA's roots); P-29: so may a removed child's
        places = places + [pathlib.Path(f) / _scratch.REL_ROOT for f in await _scratch.project_folders_of(user_id)]
    try:
        entry = await asyncio.to_thread(trash.restore, user_id, item_id, places)
    except Exception:
        if row_made:
            try:
                await _delete_chat_rows(chat["id"])
            except Exception:  # noqa: BLE001
                logger.warning("Cleanup: the row of a chat that could not be restored was left in place", exc_info=True)
        raise
    await asyncio.to_thread(trash.log, user_id, "restored", entry.kind, bytes=entry.bytes, files=entry.files)
    return entry


async def remove_item(user_id: str, item_id: str) -> trash.TrashEntry:
    entry = await asyncio.to_thread(trash.remove, user_id, item_id)
    await asyncio.to_thread(trash.log, user_id, "removed_from_trash", entry.kind, bytes=entry.bytes, files=entry.files)
    return entry


async def empty_trash(user_id: str) -> Dict[str, int]:
    result = await asyncio.to_thread(trash.empty, user_id)
    await asyncio.to_thread(trash.log, user_id, "emptied_trash", "trash", bytes=result["bytes"], ok=not result["failed"],
                            note=f"{result['removed']} items")
    return result


async def _event(user_id: str, name: str, summary: str, extra: Dict[str, Any]) -> None:
    from core.events_publisher import publish_user_event  # noqa: PLC0415
    await publish_user_event(user_id, name, "", summary=summary, extra=extra)


async def purge_expired(now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """
    Remove what has been in the trash longer than its time, for every user, and tell each user when it starts and when it is done
    (events on the user's event stream; the result is also kept for the trash list). {user id: {at, items, bytes, failed}}.
    """
    expired = await asyncio.to_thread(trash.find_expired, now)
    out: Dict[str, Dict[str, Any]] = {}
    for user_id, entries in expired.items():
        total = sum(e.bytes for e in entries)
        await _event(user_id, "cleanup.trash_purge_started", f"Clearing {len(entries)} old item{'s' if len(entries) != 1 else ''} from the trash",
                     {"items": len(entries), "bytes": total})
        result = await asyncio.to_thread(trash.purge_entries, user_id, entries, now)
        out[user_id] = result
        await asyncio.to_thread(trash.log, user_id, "purged", "trash", bytes=result["bytes"], ok=not result["failed"], note=f"{result['items']} items")
        await _event(user_id, "cleanup.trash_purge_finished",
                     f"Trash cleared: {result['items']} item{'s' if result['items'] != 1 else ''}, {result['bytes'] // _MB} MB freed"
                     + (f" ({result['failed']} could not be removed)" if result["failed"] else ""),
                     {"items": result["items"], "bytes": result["bytes"], "failed": result["failed"]})
    return out
