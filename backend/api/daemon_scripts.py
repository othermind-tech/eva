# api/daemon_scripts.py
"""
Daemon script API (P-05a): the scripts that script-mode daemons run.

A script-mode daemon (``execution_mode: "script"`` on POST /daemons) runs one of these on every run and makes no model call. The
user uploads a script here (or an agent saves one with the ``script_save`` tool, where the user sees all of it in the approval
prompt). A saved script's hash is recorded; a run refuses a file that no longer matches (see core/daemons/scripts.py).

  POST   /daemon-scripts              upload a new script (409 if the name is taken)
  PUT    /daemon-scripts/{name}       replace a script (creates it if missing)
  GET    /daemon-scripts              list the user's scripts, each with the daemons that use it
  GET    /daemon-scripts/{name}       one script's record
  GET    /daemon-scripts/{name}/content   the script's text
  DELETE /daemon-scripts/{name}       delete (409 while a daemon uses it)

The script name is the file name with its extension (``disk_report.py``); the extension picks the interpreter:
.py, .ps1, .bat / .cmd (Windows), .sh.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from config.settings import SCRIPT_MAX_BYTES
from core.auth.dependencies import get_current_auth
from core.daemons.scripts import ALLOWED_EXTENSIONS, ScriptError, ScriptInUse, script_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/daemon-scripts", tags=["daemon-scripts"])


class DaemonScriptResponse(BaseModel):
    name: str
    description: Optional[str] = None
    size_bytes: int
    sha256: str
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    used_by: List[str] = []                      # names of the daemons that run this script
    warning: Optional[str] = None                # an advisory note when a line looks dangerous (never blocks)


class DaemonScriptListResponse(BaseModel):
    scripts: List[DaemonScriptResponse]
    total: int
    allowed_extensions: List[str]


class DeleteDaemonScriptResponse(BaseModel):
    deleted: bool
    name: str


async def _response(user_id: str, row, warning: Optional[str] = None) -> DaemonScriptResponse:
    return DaemonScriptResponse(
        name=row.name, description=row.description, size_bytes=row.size_bytes, sha256=row.sha256,
        created_at=row.created_at, updated_at=row.updated_at,
        used_by=await script_registry.daemons_using(user_id, row.name), warning=warning,
    )


async def _save(user_id: str, name: str, file: UploadFile, description: Optional[str]) -> DaemonScriptResponse:
    data = await file.read(SCRIPT_MAX_BYTES + 1)
    if len(data) > SCRIPT_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"Script exceeds the maximum size of {SCRIPT_MAX_BYTES // 1024} KB.")
    try:
        saved = await script_registry.save(user_id, name, data, description)
    except ScriptError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    row = await script_registry.get(user_id, saved["name"])
    return await _response(user_id, row, saved["warning"])


@router.post("", response_model=DaemonScriptResponse, status_code=201)
async def upload_daemon_script(
    name: str = Form(..., description="Script name with its extension, e.g. disk_report.py"),
    description: Optional[str] = Form(None),
    file: UploadFile = File(..., description="The script's text (UTF-8)"),
    auth=Depends(get_current_auth),
):
    """Upload a new script. 409 if one with that name exists: use PUT to replace it."""
    user_id = auth["user_id"]
    if await script_registry.get(user_id, name.strip()) is not None:
        raise HTTPException(status_code=409, detail=f"A script named '{name}' already exists. Use PUT /daemon-scripts/{name} to replace it.")
    return await _save(user_id, name, file, description)


@router.put("/{name}", response_model=DaemonScriptResponse)
async def replace_daemon_script(
    name: str,
    description: Optional[str] = Form(None),
    file: UploadFile = File(...),
    auth=Depends(get_current_auth),
):
    """Replace a script's content (creates it when missing). The daemons that use it run the new content from their next run."""
    return await _save(auth["user_id"], name, file, description)


@router.get("", response_model=DaemonScriptListResponse)
async def list_daemon_scripts(auth=Depends(get_current_auth)):
    user_id = auth["user_id"]
    rows = await script_registry.list(user_id)
    return DaemonScriptListResponse(
        scripts=[await _response(user_id, r) for r in rows], total=len(rows), allowed_extensions=list(ALLOWED_EXTENSIONS),
    )


@router.get("/{name}", response_model=DaemonScriptResponse)
async def get_daemon_script(name: str, auth=Depends(get_current_auth)):
    user_id = auth["user_id"]
    row = await script_registry.get(user_id, name)
    if row is None:
        raise HTTPException(status_code=404, detail=f"No saved script named '{name}'.")
    return await _response(user_id, row)


@router.get("/{name}/content", response_class=PlainTextResponse)
async def get_daemon_script_content(name: str, auth=Depends(get_current_auth)):
    text = await script_registry.read(auth["user_id"], name)
    if text is None:
        raise HTTPException(status_code=404, detail=f"No saved script named '{name}' (or its file is missing).")
    return PlainTextResponse(text)


@router.delete("/{name}", response_model=DeleteDaemonScriptResponse)
async def delete_daemon_script(name: str, auth=Depends(get_current_auth)):
    try:
        deleted = await script_registry.delete(auth["user_id"], name)
    except ScriptInUse as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail=f"No saved script named '{name}'.")
    return DeleteDaemonScriptResponse(deleted=True, name=name)
