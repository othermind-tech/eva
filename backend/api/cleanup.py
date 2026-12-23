# api/cleanup.py
"""
P-21: the manual cleaner.

  POST   /cleanup/scan             what could be removed (read-only; nothing is changed)
  POST   /cleanup/run              do what the user selected: to the trash, or deleted at once, as each row says
  GET    /cleanup/trash            what is in the trash, when it goes, and the result of the last automatic purge
  POST   /cleanup/trash/restore    put one item back
  DELETE /cleanup/trash/{item_id}  remove one item from the trash now
  DELETE /cleanup/trash            empty the trash now
  GET    /cleanup/log              what the cleaner did, newest first

See core/storage/cleaner.py for what is looked for and the rules that keep it safe, core/storage/cleaner_run.py for what a run does and
core/storage/trash.py for the trash. A row carries no path: ``id`` is the kind, and an item's id is a hash. The run works the selection
out again from the disk instead of trusting a preview. While the trash purges expired items on its own, a user sees
``cleanup.trash_purge_started`` and ``cleanup.trash_purge_finished`` on /events/stream.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.auth.dependencies import get_current_auth
from core.storage import cleaner, cleaner_run, trash

logger = logging.getLogger(__name__)
router = APIRouter()
_MB = 1024 * 1024


# --- scan ----------------------------------------------------------------------------------------------------------------

class ScanRequest(BaseModel):
    categories: Optional[List[str]] = Field(default=None, description="Which categories to scan; omit for all of them.")


class ItemOut(BaseModel):
    id: str
    title: str                               # plain language
    detail: str = ""
    bytes: int = 0
    files: int = 0
    last_modified: Optional[str] = None


class CleanupRow(BaseModel):
    id: str                                  # the kind; what the run call will take
    category: str
    kind: str
    title: str                               # plain language
    detail: str                              # one line: what it is and why it can go
    bytes: int
    files: int
    item_count: int                          # how many folders, files or chats the row stands for
    items: List[ItemOut] = []                # the biggest items (at most 200), each of which can be selected on its own
    items_truncated: bool = False
    last_modified: Optional[str] = None
    safety: str                              # safe | check_first | review
    action: str                              # trash | delete | mixed | compact
    trash_bytes: int = 0                     # what would go to the trash (recoverable)
    delete_bytes: int = 0                    # what would be deleted at once (cannot be undone)
    recoverable_for_days: Optional[int] = None   # how long what goes to the trash can be put back
    selected_by_default: bool = False        # only a safe orphan row is ticked
    truncated: bool = False                  # the walk ran out of budget: the numbers are a lower bound


class ScanTotals(BaseModel):
    rows: int
    bytes: int
    trash_bytes: int
    delete_bytes: int


class ScanResponse(BaseModel):
    rows: List[CleanupRow]
    totals: ScanTotals
    categories: List[str]
    truncated: bool = False
    measured_at: str


def usage_iso(ts: float) -> Optional[str]:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None


def _row(finding: "cleaner.Finding") -> CleanupRow:
    from config.settings import CLEANUP_TRASH_DAYS  # noqa: PLC0415
    action, trash_b, delete_b = cleaner.row_action(finding)
    items, items_truncated = cleaner.preview_items(finding)
    return CleanupRow(
        id=finding.id, category=finding.category, kind=finding.kind, title=finding.title, detail=finding.detail,
        bytes=finding.bytes, files=finding.files, item_count=len(finding.items), items=[ItemOut(**i) for i in items],
        items_truncated=items_truncated, last_modified=usage_iso(finding.newest), safety=finding.safety, action=action,
        trash_bytes=trash_b, delete_bytes=delete_b, recoverable_for_days=CLEANUP_TRASH_DAYS if trash_b else None,
        selected_by_default=finding.ticked_by_default, truncated=finding.truncated,
    )


def _unknown_category(categories: Optional[List[str]]) -> None:
    unknown = [c for c in (categories or []) if c not in cleaner.CATEGORIES]
    if unknown:
        raise HTTPException(status_code=422, detail={"code": "unknown_category", "message": f"Unknown categories: {unknown}",
                                                     "categories": list(cleaner.CATEGORIES)})


@router.post("/cleanup/scan", response_model=ScanResponse)
async def cleanup_scan(req: Optional[ScanRequest] = None, auth=Depends(get_current_auth)):
    """What could be removed, grouped by kind, with sizes, a safety label and what would happen. Read-only: nothing is changed."""
    categories = req.categories if req else None
    _unknown_category(categories)
    findings, truncated = await cleaner.scan(auth["user_id"], categories)
    rows = [_row(f) for f in findings if f.items]                      # a kind with nothing found is not a row
    return ScanResponse(
        rows=rows,
        totals=ScanTotals(rows=len(rows), bytes=sum(r.bytes for r in rows), trash_bytes=sum(r.trash_bytes for r in rows),
                          delete_bytes=sum(r.delete_bytes for r in rows)),
        categories=list(categories) if categories else list(cleaner.CATEGORIES),
        truncated=truncated, measured_at=datetime.now(timezone.utc).isoformat(),
    )


# --- run -----------------------------------------------------------------------------------------------------------------

class Selection(BaseModel):
    id: str = Field(description="A row id (a kind).")
    item_ids: Optional[List[str]] = Field(default=None, description="Only these items of the row; omit for the whole row.")


class RunRequest(BaseModel):
    selections: Optional[List[Selection]] = None
    row_ids: Optional[List[str]] = Field(default=None, description="Shorthand: whole rows.")
    confirm: bool = False


class ResultOut(BaseModel):
    id: str                                  # the row
    item_id: str
    title: str
    outcome: str                             # trashed | deleted | compacted | skipped | failed
    bytes: int = 0
    reason: str = ""                         # a short code when skipped, failed, or deleted instead of trashed
    message: str = ""                        # the same in plain words


class RunTotals(BaseModel):
    trashed_items: int
    trashed_bytes: int
    deleted_items: int
    deleted_bytes: int
    compacted_bytes: int
    skipped: int
    failed: int


class RunResponse(BaseModel):
    results: List[ResultOut]
    totals: RunTotals
    truncated: bool = False


def _selections(req: RunRequest) -> Dict[str, Optional[List[str]]]:
    out: Dict[str, Optional[List[str]]] = {}
    for rid in req.row_ids or []:
        out[rid] = None                                   # the whole row
    for sel in req.selections or []:
        if sel.item_ids is None:
            out[sel.id] = None
        elif sel.id in out and out[sel.id] is None:
            continue                                          # the whole row is already selected
        else:
            out[sel.id] = sorted(set(out.get(sel.id) or []) | set(sel.item_ids))
    unknown = [k for k in out if k not in cleaner.ALL_KINDS]
    if unknown:
        raise HTTPException(status_code=422, detail={"code": "unknown_row", "message": f"Unknown rows: {unknown}"})
    return out


@router.post("/cleanup/run", response_model=RunResponse)
async def cleanup_run(req: RunRequest, auth=Depends(get_current_auth)):
    """
    Do what the user selected. ``confirm`` must be true (scan first). The selection is worked out again here, and anything in use, changed
    in the last hour or already gone is skipped and said so. Each item goes to the trash (recoverable) or is deleted at once, as its row said.
    """
    if not req.confirm:
        raise HTTPException(status_code=422, detail={"code": "confirmation_required",
                                                     "message": "Scan with POST /cleanup/scan, then send the selection with confirm: true."})
    selections = _selections(req)
    if not selections:
        raise HTTPException(status_code=422, detail={"code": "nothing_selected", "message": "Nothing was selected."})
    try:
        report = await cleaner_run.run(auth["user_id"], selections)
    except cleaner_run.AlreadyRunning:
        raise HTTPException(status_code=409, detail={"code": "cleanup_running", "message": "A cleanup is already running. Wait for it to finish."})
    results = [ResultOut(id=r.kind, item_id=r.item_id, title=r.title, outcome=r.outcome, bytes=r.bytes, reason=r.reason, message=r.message)
               for r in report.results]
    return RunResponse(
        results=results,
        totals=RunTotals(trashed_items=report.count("trashed"), trashed_bytes=report.bytes_of("trashed"),
                         deleted_items=report.count("deleted"), deleted_bytes=report.bytes_of("deleted"),
                         compacted_bytes=report.bytes_of("compacted"), skipped=report.count("skipped"), failed=report.count("failed")),
        truncated=report.truncated,
    )


# --- the trash -----------------------------------------------------------------------------------------------------------

class TrashItemOut(BaseModel):
    id: str
    kind: str
    title: str
    bytes: int
    files: int
    trashed_at: str
    expires_at: str
    days_left: int
    # 2026-12-07 (frontend's live check of P-27): only these keys of what the trash keeps for a restore are shown; the rest of it (a deleted
    # chat's own row, for one) never leaves the server. `reason`: "cleared by the model" | "expired" (scratch items); `conversation_id`.
    extra: Dict[str, Any] = {}


_SHOWN_EXTRA = ("reason", "conversation_id")


class LastPurge(BaseModel):
    at: str
    items: int
    bytes: int
    failed: int = 0


class TrashResponse(BaseModel):
    items: List[TrashItemOut]
    total_bytes: int
    cap_bytes: int
    kept_for_days: int
    last_purge: Optional[LastPurge] = None


_STATUS = {"not_found": 404, "conflict": 409, "outside_roots": 422}


def _http(exc: trash.TrashError) -> HTTPException:
    return HTTPException(status_code=_STATUS.get(exc.code, 500), detail={"code": exc.code, "message": exc.message})


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _trash_item(e: "trash.TrashEntry", now: float) -> TrashItemOut:
    return TrashItemOut(id=e.id, kind=e.kind, title=e.title, bytes=e.bytes, files=e.files, trashed_at=_iso(e.trashed_at),
                        expires_at=_iso(e.expires_at), days_left=max(0, int((e.expires_at - now + 86399) // 86400)),
                        extra={k: v for k, v in (e.extra or {}).items() if k in _SHOWN_EXTRA and isinstance(v, str)})


@router.get("/cleanup/trash", response_model=TrashResponse)
async def cleanup_trash(auth=Depends(get_current_auth)):
    """What is in the trash and when each item goes, plus the result of the last automatic purge (for a screen to show on opening)."""
    from config.settings import CLEANUP_TRASH_DAYS, CLEANUP_TRASH_MAX_TOTAL_MB  # noqa: PLC0415
    user_id = auth["user_id"]
    entries = await asyncio.to_thread(trash.list_entries, user_id)
    purge = await asyncio.to_thread(trash.last_purge, user_id)
    now = time.time()
    return TrashResponse(
        items=[_trash_item(e, now) for e in entries], total_bytes=sum(e.bytes for e in entries),
        cap_bytes=CLEANUP_TRASH_MAX_TOTAL_MB * _MB, kept_for_days=CLEANUP_TRASH_DAYS,
        last_purge=LastPurge(at=_iso(purge["at"]), items=int(purge.get("items", 0)), bytes=int(purge.get("bytes", 0)),
                             failed=int(purge.get("failed", 0))) if purge else None)


class RestoreRequest(BaseModel):
    item_id: str


@router.post("/cleanup/trash/restore", response_model=TrashItemOut)
async def cleanup_trash_restore(req: RestoreRequest, auth=Depends(get_current_auth)):
    """Put one item back where it came from. 404 when it is not in the trash (or has expired), 409 when something is in its way."""
    try:
        entry = await cleaner_run.restore_item(auth["user_id"], req.item_id)
    except trash.TrashError as exc:
        raise _http(exc)
    return _trash_item(entry, time.time())


@router.delete("/cleanup/trash/{item_id}")
async def cleanup_trash_delete(item_id: str, auth=Depends(get_current_auth)):
    """Remove one item from the trash now, for good."""
    try:
        entry = await cleaner_run.remove_item(auth["user_id"], item_id)
    except trash.TrashError as exc:
        raise _http(exc)
    return {"removed": True, "item_id": entry.id, "bytes": entry.bytes}


@router.delete("/cleanup/trash")
async def cleanup_trash_empty(auth=Depends(get_current_auth)):
    """Empty the trash now, for good."""
    result = await cleaner_run.empty_trash(auth["user_id"])
    return {"removed_items": result["removed"], "bytes": result["bytes"], "failed": result["failed"]}


@router.get("/cleanup/log")
async def cleanup_log(limit: int = Query(50, ge=1, le=500), auth=Depends(get_current_auth)):
    """What the cleaner did for this user, newest first: when, what, how much. Never a path."""
    lines = await asyncio.to_thread(trash.read_log, auth["user_id"], limit)
    return {"entries": [{**l, "at": _iso(l["at"])} for l in lines]}
