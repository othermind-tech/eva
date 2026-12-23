# api/defaults.py
"""
EVA's defaults (ORG-01, 2026-12-08): what the pack holds and what this user did with each item.

  GET  /defaults                                every default (agents, skills, MCPs): its internal id, plain name, state for this user
                                                (installed, deleted, clash: the user has their own item with that name), version, settings
  POST /defaults/{kind}/{name}/restore          put a default back as the pack has it (a deleted one is installed again; the user's
                                                settings on it are cleared). 404 no such default; 409 the user has their own item with
                                                its name
  PUT  /defaults/skill/{name}/settings          a default skill's on/off switch ({"enabled": false}: listed, never offered to the model).
                                                A default agent's settings go through PUT /agents/{name}, a default MCP's switch through
                                                PUT /mcp/{id}
  POST /defaults/sync                           bring this user's defaults in line with the pack now (it also runs on every start)

Deleting a default goes through each kind's own DELETE (agents, skills, MCPs); it stays deleted through every update until restored.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.auth.dependencies import get_current_auth
from core.defaults import rules as _rules

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/defaults", tags=["Defaults"])


class DefaultItem(BaseModel):
    id: str
    kind: str
    name: str
    description: str = ""
    state: str
    version: str
    installed_version: Optional[str] = None
    settings: Dict[str, Any] = {}


class RestoreResult(BaseModel):
    kind: str
    name: str
    state: Optional[str] = None
    errors: List[str] = []


class SkillSettings(BaseModel):
    enabled: bool


class SyncResult(BaseModel):
    installed: List[str] = []
    updated: List[str] = []
    converted: List[str] = []
    kept_as_own: List[str] = []
    clashes: List[str] = []
    retired: List[str] = []
    errors: List[str] = []


@router.get("", response_model=List[DefaultItem])
async def list_defaults(auth=Depends(get_current_auth)):
    return await asyncio.to_thread(_rules.listing, auth["user_id"])


@router.post("/sync", response_model=SyncResult)
async def sync_defaults(auth=Depends(get_current_auth)):
    from core.defaults.sync import sync_user  # noqa: PLC0415
    return await sync_user(auth["user_id"])


@router.post("/{kind}/{name}/restore", response_model=RestoreResult)
async def restore_default(kind: str, name: str, auth=Depends(get_current_auth)):
    if kind not in ("agent", "skill", "mcp"):
        raise HTTPException(status_code=404, detail=f"Unknown kind '{kind}': use agent, skill or mcp.")
    try:
        return await _rules.restore_default(auth["user_id"], kind, name)
    except _rules.DefaultsError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


@router.put("/skill/{name}/settings", response_model=DefaultItem)
async def set_skill_settings(name: str, body: SkillSettings, auth=Depends(get_current_auth)):
    from core.defaults import state as _state  # noqa: PLC0415
    from core.defaults.pack import item_id  # noqa: PLC0415
    from core.skills.registry import reset_skill_registry  # noqa: PLC0415
    user_id = auth["user_id"]
    if not _rules.is_default_name("skill", name):
        raise HTTPException(status_code=404, detail=f"EVA has no default skill named '{name}'.")
    entry = _state.entry(user_id, item_id("skill", name)) or {}
    if entry.get("state") in (_state.DELETED, _state.CLASH):
        raise HTTPException(status_code=409, detail=f"The default skill '{name}' is not installed for you ({entry.get('state')}).")
    _state.update(user_id, item_id("skill", name), settings={"enabled": body.enabled})
    reset_skill_registry(user_id)
    return next(i for i in await asyncio.to_thread(_rules.listing, user_id) if i["id"] == item_id("skill", name))
