# api/storage.py
"""
H-01c: where the disk space goes (read-only).

  GET /projects/{project_id}/storage   the project's storage by sector, for the project overview
  GET /storage                         the account's storage: everything outside projects by sector, one line per project,
                                       the free disk space and the free-disk floor (H-01a), and the shared database and logs

Nothing here changes anything; see core/storage/usage.py for the sectors. The walk runs in a worker thread with a budget
(Q-10); a sector that ran out of it is marked `truncated` and its number is a lower bound.
"""

import asyncio
import logging
import threading
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from config.settings import STORAGE_REPORT_MAX_ENTRIES, STORAGE_REPORT_MAX_SECONDS
from core.auth.dependencies import get_current_auth
from core.db.models import Conversation, DaemonConfig
from core.db.repository import ProjectRepo
from core.db.session import AsyncSessionLocal
from core.storage import disk_guard, usage

logger = logging.getLogger(__name__)
router = APIRouter()


class StorageItem(BaseModel):
    id: str
    name: Optional[str] = None            # the conversation's title, when it has one
    bytes: int
    files: int
    last_modified: Optional[str] = None


class StorageSector(BaseModel):
    key: str                               # workspace | notes | uploads | knowledge | scratch | records | restore_points | ...
    label: str
    bytes: int
    files: int
    items: Optional[int] = None            # how many conversations (for the per-conversation sectors)
    last_modified: Optional[str] = None
    truncated: bool = False                # the walk ran out of budget: bytes is a lower bound
    external: bool = False                 # in the user's own folder, outside EVA's storage; not in the total
    note: Optional[str] = None
    top: List[StorageItem] = []            # the biggest conversations in the sector


class DiskInfo(BaseModel):
    free_bytes: Optional[int] = None
    total_bytes: Optional[int] = None
    floor_bytes: int = 0                   # EVA refuses writes below this (EVA_MIN_FREE_DISK_MB); 0 = guard off
    below_floor: bool = False


class ProjectStorageResponse(BaseModel):
    project_id: str
    total_bytes: int                       # EVA's own storage for the project (external folders excluded)
    sectors: List[StorageSector]
    truncated: bool = False
    disk: DiskInfo
    measured_at: str


class ProjectLine(BaseModel):
    project_id: str
    name: str
    status: str
    bytes: int
    external_bytes: int = 0


class AccountStorageResponse(BaseModel):
    total_bytes: int                       # everything of the user's in EVA's storage (all projects included)
    sectors: List[StorageSector]           # outside any project
    projects: List[ProjectLine]
    app: Dict[str, Optional[int]]          # database_bytes, logs_bytes: shared by every user, not in the total
    truncated: bool = False
    disk: DiskInfo
    measured_at: str


def _disk() -> DiskInfo:
    info = disk_guard.usage()
    floor = disk_guard.floor_bytes()
    if info is None:
        return DiskInfo(floor_bytes=floor)
    return DiskInfo(free_bytes=info["free_bytes"], total_bytes=info["total_bytes"], floor_bytes=floor,
                    below_floor=bool(floor and info["free_bytes"] < floor))


async def _titles(user_id: str, sectors: List[dict]) -> None:
    """Fill in the names of the `top` items: a chat's title, or "Daemon <name>" (a daemon's files are under its id)."""
    ids = {item["id"] for s in sectors for item in s["top"]}
    if not ids:
        return
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(Conversation.id, Conversation.title).where(
            Conversation.user_id == user_id, Conversation.id.in_(ids)))).all()
        daemons = (await db.execute(select(DaemonConfig.id, DaemonConfig.name).where(
            DaemonConfig.user_id == user_id, DaemonConfig.id.in_(ids)))).all()
    names = {did: f"Daemon {name}" for did, name in daemons}
    names.update({cid: title for cid, title in rows})
    for s in sectors:
        for item in s["top"]:
            item["name"] = names.get(item["id"])


def _external(workspace_path: Optional[str]) -> bool:
    from api.projects import _is_external_workspace  # noqa: PLC0415
    return _is_external_workspace(workspace_path)


async def _in_thread(fn, budget: usage.Budget):
    try:
        return await asyncio.to_thread(fn)
    except asyncio.CancelledError:
        budget.stop.set()          # a thread cannot be killed: tell the walk to stop
        raise
    finally:
        budget.stop.set()


def _budget() -> usage.Budget:
    return usage.Budget(max_entries=STORAGE_REPORT_MAX_ENTRIES, max_seconds=STORAGE_REPORT_MAX_SECONDS)


@router.get("/projects/{project_id}/storage", response_model=ProjectStorageResponse)
async def project_storage(project_id: str, auth=Depends(get_current_auth)):
    """Storage of one project by sector, for the project overview (read-only)."""
    user_id = auth["user_id"]
    async with AsyncSessionLocal() as db:
        project = await ProjectRepo.get(db, project_id=project_id, user_id=user_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    budget = _budget()
    external = _external(project.workspace_path)
    sectors = await _in_thread(
        lambda: usage.project_sectors(user_id, project_id, project.workspace_path, external, budget), budget)
    await _titles(user_id, sectors)
    return ProjectStorageResponse(project_id=project_id, total_bytes=usage.total_of(sectors), sectors=sectors,
                                  truncated=budget.truncated or any(s["truncated"] for s in sectors), disk=_disk(),
                                  measured_at=datetime.now(timezone.utc).isoformat())


@router.get("/storage", response_model=AccountStorageResponse)
async def account_storage(auth=Depends(get_current_auth)):
    """Storage of the account: outside projects by sector, one line per project, free disk space (read-only)."""
    user_id = auth["user_id"]
    async with AsyncSessionLocal() as db:
        projects = await ProjectRepo.list_for_user(db, user_id)
    budget = _budget()

    def work():
        lines, project_total = [], 0
        for p in projects:
            external = _external(p.workspace_path)
            secs = usage.project_sectors(user_id, p.id, p.workspace_path, external, budget)
            mine = usage.total_of(secs)
            project_total += mine
            lines.append({"project_id": p.id, "name": p.name, "status": p.status, "bytes": mine,
                          "external_bytes": sum(s["bytes"] for s in secs if s.get("external"))})
        return usage.account_sectors(user_id, budget), lines, project_total, usage.app_sizes()

    sectors, lines, project_total, app = await _in_thread(work, budget)
    await _titles(user_id, sectors)
    lines.sort(key=lambda l: l["bytes"], reverse=True)
    return AccountStorageResponse(total_bytes=usage.total_of(sectors) + project_total, sectors=sectors, projects=lines, app=app,
                                  truncated=budget.truncated or any(s["truncated"] for s in sectors), disk=_disk(),
                                  measured_at=datetime.now(timezone.utc).isoformat())

# ---------------------------------------------------------------------------------------------------------------------------
# Giving space back (H-01): scratch files and restore points, preview then confirm
# ---------------------------------------------------------------------------------------------------------------------------

from typing import Any  # noqa: E402

from pydantic import Field  # noqa: E402

from core.storage import clear  # noqa: E402


class ClearRequest(BaseModel):
    """What to clear and which conversations. Give at least one of conversation_ids, project_id, older_than_days."""
    what: List[str]                                    # "scratch" and/or "restore_points"
    conversation_ids: Optional[List[str]] = None
    project_id: Optional[str] = None                   # every conversation of this project
    older_than_days: Optional[int] = Field(default=None, ge=1)    # only what has not been touched for this many days


class ClearApplyRequest(ClearRequest):
    confirm: bool = False                              # must be true: the preview comes first


class ClearKind(BaseModel):
    bytes: int
    files: int
    last_modified: Optional[str] = None
    truncated: bool = False


class ClearPreviewItem(BaseModel):
    conversation_id: str
    name: Optional[str] = None
    project_id: Optional[str] = None
    scratch: Optional[ClearKind] = None
    restore_points: Optional[ClearKind] = None


class ClearPreviewResponse(BaseModel):
    what: List[str]
    items: List[ClearPreviewItem]
    total_bytes: int
    total_files: int
    skipped_running: List[str] = []                    # conversations with a response in progress: left alone
    truncated: bool = False
    notes: List[str]                                   # what the user should be told before confirming


class ClearedKind(BaseModel):
    bytes_freed: int
    files_removed: int
    errors: List[str] = []


class ClearedItem(BaseModel):
    conversation_id: str
    name: Optional[str] = None
    project_id: Optional[str] = None
    scratch: Optional[ClearedKind] = None
    restore_points: Optional[ClearedKind] = None


class ClearResponse(BaseModel):
    cleared: List[ClearedItem]
    skipped_running: List[str] = []
    bytes_freed: int
    files_removed: int
    had_errors: bool = False


_NOTES = {
    # Shown as they are, for chats and daemons alike. "Move to project" is the app's name for the action.
    clear.SCRATCH: "Working files are what runs wrote into the chat's folder. They are deleted for good; messages and run history are not "
                   "touched. To keep a chat's files, use \"Move to project\" first.",
    clear.RESTORE_POINTS: "Restore points let a rewind put files back, and let a rewind be undone. After clearing them, a rewind can no "
                          "longer put those files back, and a rewind already done cannot be undone. Messages are not affected, and "
                          "rewinding them still works.",
}


def _validated(req: ClearRequest) -> List[str]:
    kinds = list(dict.fromkeys(req.what or []))
    if not kinds or any(k not in clear.KINDS for k in kinds):
        raise HTTPException(status_code=422, detail=f"'what' must be a non-empty list of {list(clear.KINDS)}")
    if not (req.conversation_ids or req.project_id or req.older_than_days):
        raise HTTPException(status_code=422, detail="Say which conversations: conversation_ids, project_id or older_than_days")
    return kinds


async def _rows(user_id: str, req: ClearRequest):
    """The user's conversations the request names: (id, title, project_id)."""
    stmt = select(Conversation.id, Conversation.title, Conversation.project_id).where(Conversation.user_id == user_id)
    if req.conversation_ids:
        stmt = stmt.where(Conversation.id.in_(req.conversation_ids))
    if req.project_id:
        stmt = stmt.where(Conversation.project_id == req.project_id)
    async with AsyncSessionLocal() as db:
        return [(cid, title, pid) for cid, title, pid in (await db.execute(stmt)).all()]


async def _daemon_rows(user_id: str, req: ClearRequest, kinds: List[str]):
    """
    The daemons the request names, as (id, name, project_id), and which kinds apply to them. Their restore points go with any
    selection (nothing can use them). Their working files only when the daemon itself is named: a daemon may keep things there
    from one run to the next.
    """
    wanted = kinds if req.conversation_ids else [k for k in kinds if k == clear.RESTORE_POINTS]
    if not wanted:
        return [], wanted
    stmt = select(DaemonConfig.id, DaemonConfig.name, DaemonConfig.project_id).where(DaemonConfig.user_id == user_id)
    if req.conversation_ids:
        stmt = stmt.where(DaemonConfig.id.in_(req.conversation_ids))
    if req.project_id:
        stmt = stmt.where(DaemonConfig.project_id == req.project_id)
    async with AsyncSessionLocal() as db:
        return [(did, f"Daemon {name}", pid) for did, name, pid in (await db.execute(stmt)).all()], wanted


def _split_running(rows):
    from core.execution import execution_registry  # noqa: PLC0415
    from core.execution.models import ExecutionStatus  # noqa: PLC0415
    busy = {ExecutionStatus.RUNNING, ExecutionStatus.PENDING, ExecutionStatus.AWAITING_APPROVAL, ExecutionStatus.AWAITING_INPUT}
    free, running = [], []
    for row in rows:
        latest = execution_registry.get_latest(row[0])
        (running if latest is not None and latest.status in busy else free).append(row)
    return free, running


@router.post("/storage/clear-preview", response_model=ClearPreviewResponse)
async def clear_preview(req: ClearRequest, auth=Depends(get_current_auth)):
    """What a clear would free: per conversation, scratch files and/or restore points. Read-only; nothing is deleted."""
    user_id = auth["user_id"]
    kinds = _validated(req)
    free, running = _split_running(await _rows(user_id, req))
    daemons, daemon_kinds = await _daemon_rows(user_id, req, kinds)
    daemons, busy_daemons = _split_running(daemons)
    running += busy_daemons
    cutoff = clear.cutoff_for(req.older_than_days) if req.older_than_days else None
    budget = _budget()
    chosen = await _in_thread(lambda: clear.select(user_id, free, kinds, cutoff, budget)
                              + clear.select(user_id, daemons, daemon_kinds, cutoff, budget), budget)
    items, total_bytes, total_files, truncated = [], 0, 0, budget.truncated
    for target, measured in chosen:
        item: Dict[str, Any] = {"conversation_id": target.conversation_id, "name": target.title, "project_id": target.project_id}
        for kind, m in measured.items():
            item[kind] = {"bytes": m["bytes"], "files": m["files"], "last_modified": usage._iso(m["newest"]), "truncated": m["truncated"]}
            total_bytes += m["bytes"]
            total_files += m["files"]
            truncated = truncated or m["truncated"]
        items.append(item)
    items.sort(key=lambda i: sum((i.get(k) or {}).get("bytes", 0) for k in clear.KINDS), reverse=True)
    return ClearPreviewResponse(what=kinds, items=items, total_bytes=total_bytes, total_files=total_files,
                                skipped_running=[r[0] for r in running], truncated=truncated, notes=[_NOTES[k] for k in kinds])


@router.post("/storage/clear", response_model=ClearResponse)
async def clear_apply(req: ClearApplyRequest, auth=Depends(get_current_auth)):
    """
    Clear scratch files and/or restore points of the named conversations. `confirm` must be true (call the preview first). The
    selection is worked out again here; a conversation with a response in progress is skipped. Deleted for good.
    """
    user_id = auth["user_id"]
    kinds = _validated(req)
    if not req.confirm:
        raise HTTPException(status_code=422, detail={"code": "confirmation_required",
                                                     "message": "Preview with POST /storage/clear-preview, then send the same request with confirm: true."})
    free, running = _split_running(await _rows(user_id, req))
    daemons, daemon_kinds = await _daemon_rows(user_id, req, kinds)
    daemons, busy_daemons = _split_running(daemons)
    running += busy_daemons
    cutoff = clear.cutoff_for(req.older_than_days) if req.older_than_days else None
    budget = _budget()

    def work():
        return clear.apply_selection(clear.select(user_id, free, kinds, cutoff, budget)
                                     + clear.select(user_id, daemons, daemon_kinds, cutoff, budget))

    results = await _in_thread(work, budget)
    freed = files = 0
    errors = False
    for r in results:
        for kind in clear.KINDS:
            if kind in r:
                freed += r[kind]["bytes_freed"]
                files += r[kind]["files_removed"]
                errors = errors or bool(r[kind]["errors"])
    logger.info("[STORAGE] cleared %s for %d conversation(s): %d bytes", kinds, len(results), freed, extra={"user_id": user_id})
    return ClearResponse(cleared=results, skipped_running=[r[0] for r in running], bytes_freed=freed, files_removed=files, had_errors=errors)
