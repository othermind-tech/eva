# core/defaults/sync.py
"""
Bring each user's defaults in line with EVA's pack (ORG-01, decisions of 2026-12-08).

Runs at signup, on every start (for every user: the first start after an update is how new and changed defaults arrive), and on the
manual re-sync endpoints. For each default in the pack:
  * new to the user: installed (an agent and an MCP get their row; a skill is read straight from the pack, nothing is copied);
  * deleted by the user: left alone, until they restore it;
  * the user has an item of their own with that name: left alone, the default is not installed for them, and they are told (state ``clash``);
  * changed in the pack: updated (defaults are read-only, so nothing of the user's is overwritten), keeping the settings the user chose
    (agent: on/off, model, provider, step limit; skill and MCP: on/off);
  * dropped from the pack: retired (its row goes; the user's own copies never do).

The first sync after this change also converts each user's earlier copies of the defaults: a copy the user never edited becomes the default
(a skill's copied folder is removed: it is now read from the pack); one they edited becomes their own item, ``<name>-edited``, and the
default is installed beside it. Nothing of the user's is lost. Edited means changed after it was copied (an agent or MCP row updated after it
was made, a skill file changed after its folder was copied); a copy of an older version of a default is not an edit.
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import re
import shutil
from datetime import timedelta
from typing import Any, Dict, List, Optional

from core.defaults import pack as _pack
from core.defaults import state as _state

logger = logging.getLogger(__name__)

AGENT_FIELDS = ("description", "system_prompt", "tools", "allowed_mcp_servers")      # the pack's; read-only
AGENT_SETTABLE = ("model", "provider", "max_steps")                                 # the user may choose these (and on/off)
MCP_FIELDS = ("transport", "command", "args", "env", "cwd", "url", "headers")
_EDITED_AFTER = timedelta(seconds=5)

_locks: Dict[str, asyncio.Lock] = {}


def _lock(user_id: str) -> asyncio.Lock:
    return _locks.setdefault(user_id, asyncio.Lock())


def _new_result() -> Dict[str, Any]:
    return {"installed": [], "updated": [], "converted": [], "kept_as_own": [], "clashes": [], "retired": [], "errors": []}


def free_name(taken: set, base: str) -> str:
    """``base`` or ``base-2``, ``base-3``... whichever is not taken."""
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


# ---------------------------------------------------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------------------------------------------------

async def sync_user(user_id: str, *, kinds=_pack.KINDS) -> Dict[str, Any]:
    """Sync one user's defaults. Returns what changed (names per action) and any errors. Never raises."""
    result = _new_result()
    async with _lock(user_id):
        with _state.batch(user_id):                                     # the registry is written once, at the end
            try:
                pack = await asyncio.to_thread(_pack.current)
                result["errors"].extend(f"pack: {p}" for p in pack.problems)
                if "agent" in kinds:
                    await _sync_agents(user_id, pack, result)
                if "skill" in kinds:
                    await asyncio.to_thread(_sync_skills, user_id, pack, result)
                if "mcp" in kinds:
                    await _sync_mcps(user_id, pack, result)
            except Exception as exc:  # noqa: BLE001 -- a sync must never stop a start or a signup
                logger.warning("[DEFAULTS] Sync failed for user %s", user_id, exc_info=True)
                result["errors"].append(f"sync failed: {type(exc).__name__}: {exc}")
    if result["clashes"]:
        await _tell_clashes(user_id, result["clashes"])
    changed = {k: v for k, v in result.items() if v and k != "errors"}
    if changed or result["errors"]:
        logger.info("[DEFAULTS] Synced user %s: %s%s", user_id, changed, f"; errors: {result['errors']}" if result["errors"] else "")
    return result


async def sync_all_users() -> Dict[str, Any]:
    """Every user's defaults (on every start). Never raises."""
    from sqlalchemy import select  # noqa: PLC0415
    from core.db.models import User  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    summary: Dict[str, Any] = {"users": 0, "errors": []}
    try:
        async with AsyncSessionLocal() as db:
            user_ids = [r[0] for r in (await db.execute(select(User.id))).all()]
    except Exception as exc:  # noqa: BLE001
        summary["errors"].append(f"cannot list users: {exc}")
        return summary
    for user_id in user_ids:
        res = await sync_user(user_id)
        summary["users"] += 1
        summary["errors"].extend(f"{user_id}: {e}" for e in res["errors"])
    return summary


# ---------------------------------------------------------------------------------------------------------------------
# agents
# ---------------------------------------------------------------------------------------------------------------------

def _agent_values(item: _pack.Item) -> Dict[str, Any]:
    d = item.data
    return {"description": d.get("description", ""), "system_prompt": d.get("system_prompt", ""), "tools": d.get("tools") or None,
            "allowed_mcp_servers": d.get("allowed_mcp_servers") or None, "model": d.get("model") or None,
            "provider": d.get("provider") or None, "max_steps": int(d.get("max_steps", 10))}


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, list) or isinstance(b, list):
        return sorted(a or []) == sorted(b or [])
    return (a or None) == (b or None) if not isinstance(a, (int, float)) else a == b


def _was_updated(row: Any) -> bool:
    created, updated = getattr(row, "created_at", None), getattr(row, "updated_at", None)
    return bool(created and updated and updated - created > _EDITED_AFTER)


async def _sync_agents(user_id: str, pack: _pack.Pack, result: Dict[str, Any]) -> None:
    from core.agents.registry import subagent_registry  # noqa: PLC0415
    rows = {r.name: r for r in await subagent_registry.list(user_id)}
    entries = _state.read(user_id)
    for item in pack.of("agent"):
        iid, e = item.id, entries.get(item.id)
        row = rows.get(item.name)
        values = _agent_values(item)
        try:
            if e and e.get("state") == _state.DELETED:
                continue
            if row is not None and not row.is_default:
                if not e or e.get("state") != _state.CLASH:
                    _state.update(user_id, iid, state=_state.CLASH, version=None)
                    result["clashes"].append(f"agent {item.name}")
                continue
            if row is not None and e is None:                     # the first sync after this change: an earlier copy of the default
                differs = [f for f in AGENT_FIELDS if not _same(getattr(row, f, None), values[f])]
                if differs and _was_updated(row):
                    own = free_name(set(rows), f"{item.name}-edited")
                    await _rename_agent(user_id, item.name, own)
                    rows[own] = rows.pop(item.name)
                    result["kept_as_own"].append(f"agent {item.name} -> {own}")
                    row = None
                else:
                    settings = {f: getattr(row, f) for f in AGENT_SETTABLE
                                if getattr(row, f, None) is not None and not _same(getattr(row, f), values[f])}
                    if getattr(row, "enabled", True) is False:
                        settings["enabled"] = False
                    await _write_agent(user_id, item, values, settings)
                    _state.update(user_id, iid, state=_state.INSTALLED, version=item.version, settings=settings or None)
                    result["converted"].append(f"agent {item.name}")
                    continue
            if row is None:
                settings = (e or {}).get("settings") or {}
                await _write_agent(user_id, item, values, settings)
                _state.update(user_id, iid, state=_state.INSTALLED, version=item.version)
                result["installed"].append(f"agent {item.name}")
                continue
            if e.get("version") != item.version or e.get("state") != _state.INSTALLED:
                await _write_agent(user_id, item, values, e.get("settings") or {})
                _state.update(user_id, iid, state=_state.INSTALLED, version=item.version)
                result["updated"].append(f"agent {item.name}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[DEFAULTS] agent %s for user %s", item.name, user_id, exc_info=True)
            result["errors"].append(f"agent {item.name}: {exc}")
    await _retire(user_id, "agent", pack, result)


async def _write_agent(user_id: str, item: _pack.Item, values: Dict[str, Any], settings: Dict[str, Any]) -> None:
    """The default's row as the pack has it, with the settings the user chose on top: one read and one write, in one session."""
    from sqlalchemy import select  # noqa: PLC0415
    from core.db.models import SubagentConfig  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    data = dict(values)
    for f in AGENT_SETTABLE:
        if f in settings:
            data[f] = settings[f]
    data.update(is_default=True, enabled=settings.get("enabled", True) is not False, project_id=None)
    async with AsyncSessionLocal() as db:
        row = (await db.execute(select(SubagentConfig).where(SubagentConfig.user_id == user_id,
                                                             SubagentConfig.name == item.name))).scalar_one_or_none()
        if row is None:
            db.add(SubagentConfig(user_id=user_id, name=item.name, **data))
        else:
            for key, value in data.items():
                setattr(row, key, value)
        await db.commit()


async def _rename_agent(user_id: str, old: str, new: str) -> None:
    from sqlalchemy import update  # noqa: PLC0415
    from core.db.models import SubagentConfig  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    async with AsyncSessionLocal() as db:
        await db.execute(update(SubagentConfig).where(SubagentConfig.user_id == user_id, SubagentConfig.name == old).values(
            name=new, is_default=False))
        await db.commit()


# ---------------------------------------------------------------------------------------------------------------------
# skills (blocking: run in a worker thread)
# ---------------------------------------------------------------------------------------------------------------------

def _folder_matches(user_copy: pathlib.Path, item: _pack.Item) -> bool:
    try:
        return _pack._hash_folder(user_copy) == item.version if item.path.is_dir() else False
    except OSError:
        return False


def _edited_after_copy(folder: pathlib.Path) -> bool:
    """A skill folder copied with its files' own times (the seeder's copytree): edited when a file changed after the folder was made."""
    try:
        made = folder.stat().st_ctime
        return any(f.stat().st_mtime > made + _EDITED_AFTER.total_seconds() for f in folder.rglob("*") if f.is_file())
    except OSError:
        return True


def _rename_skill(folder: pathlib.Path, new: str) -> pathlib.Path:
    target = folder.with_name(new)
    folder.rename(target)
    md = target / "SKILL.md"
    text = md.read_text(encoding="utf-8")
    md.write_text(re.sub(r"^(name:\s*)[\"']?[^\"'\r\n]+[\"']?\s*$", rf"\g<1>{new}", text, count=1, flags=re.M), encoding="utf-8")
    return target


def _sync_skills(user_id: str, pack: _pack.Pack, result: Dict[str, Any]) -> None:
    from utils.workspace import get_user_skills_dir  # noqa: PLC0415
    user_dir = get_user_skills_dir(user_id)
    entries = _state.read(user_id)
    for item in pack.of("skill"):
        iid, e = item.id, entries.get(item.id)
        own = user_dir / item.name
        try:
            if e and e.get("state") == _state.DELETED:
                continue
            if e is None and (own / "SKILL.md").is_file():             # the first sync after this change: an earlier copy
                if _folder_matches(own, item) or not _edited_after_copy(own):
                    shutil.rmtree(own)
                    result["converted"].append(f"skill {item.name}")
                else:
                    taken = {p.name for p in user_dir.iterdir()}
                    new = free_name(taken, f"{item.name}-edited")
                    _rename_skill(own, new)
                    result["kept_as_own"].append(f"skill {item.name} -> {new}")
            elif (own / "SKILL.md").is_file():                          # a skill of the user's own with a default's name
                if not e or e.get("state") != _state.CLASH:
                    _state.update(user_id, iid, state=_state.CLASH, version=None)
                    result["clashes"].append(f"skill {item.name}")
                continue
            _pack.skill_folder(item)                                    # a zipped default is opened into the cache now, not mid-run
            if not e or e.get("state") != _state.INSTALLED or e.get("version") != item.version:
                _state.update(user_id, iid, state=_state.INSTALLED, version=item.version)
                result["updated" if e and e.get("state") == _state.INSTALLED else "installed"].append(f"skill {item.name}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[DEFAULTS] skill %s for user %s", item.name, user_id, exc_info=True)
            result["errors"].append(f"skill {item.name}: {exc}")
    for iid, e in list(_state.read(user_id).items()):                   # dropped from the pack: nothing to delete, it was read from it
        if iid.startswith(f"{_pack.ID_PREFIX}:skill:") and iid.split(":", 2)[2] not in pack.names("skill"):
            _state.remove(user_id, iid)
            result["retired"].append(f"skill {iid.split(':', 2)[2]}")
    from core.skills.registry import reset_skill_registry  # noqa: PLC0415
    reset_skill_registry(user_id)


# ---------------------------------------------------------------------------------------------------------------------
# MCPs
# ---------------------------------------------------------------------------------------------------------------------

def _mcp_values(user_id: str, item: _pack.Item) -> Dict[str, Any]:
    from core.defaults.seeder import _mcp_placeholders, _resolve_placeholders  # noqa: PLC0415
    placeholders = _mcp_placeholders(user_id)
    return {f: (_resolve_placeholders(item.data[f], placeholders) if item.data.get(f) is not None else None) for f in MCP_FIELDS}


async def _sync_mcps(user_id: str, pack: _pack.Pack, result: Dict[str, Any]) -> None:
    from core.db.repository import MCPRepo  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    from core.defaults.seeder import _validate_mcp_definition  # noqa: PLC0415
    async with AsyncSessionLocal() as db:
        rows = {c.name: c for c in await MCPRepo.list_configs(db, user_id)}
    entries = _state.read(user_id)
    for item in pack.of("mcp"):
        iid, e = item.id, entries.get(item.id)
        row = rows.get(item.name)
        try:
            problem = _validate_mcp_definition(item.data)
            if problem:
                raise ValueError(problem)
            values = _mcp_values(user_id, item)
            if e and e.get("state") == _state.DELETED:
                continue
            if row is not None and e is None and not row.is_default:     # the first sync after this change: an earlier copy
                # an MCP's on/off switch also moves its updated_at, and its arguments are EVA's own across versions: only a changed
                # command, transport or address makes it the user's own
                differs = [f for f in ("transport", "command", "url") if not _same(getattr(row, f, None), values[f])]
                if differs:
                    own = free_name(set(rows), f"{item.name}-edited")
                    async with AsyncSessionLocal() as db:
                        cfg = await MCPRepo.get_config(db, user_id, row.id)
                        await MCPRepo.update_config(db, cfg, {"name": own})
                    rows[own] = rows.pop(item.name)
                    result["kept_as_own"].append(f"mcp {item.name} -> {own}")
                    row = None
                else:
                    settings = {"enabled": bool(row.enabled)}
                    async with AsyncSessionLocal() as db:
                        cfg = await MCPRepo.get_config(db, user_id, row.id)
                        await MCPRepo.update_config(db, cfg, {**values, "is_default": True})
                    _state.update(user_id, iid, state=_state.INSTALLED, version=item.version, settings=settings)
                    result["converted"].append(f"mcp {item.name}")
                    continue
            if row is not None and not row.is_default:
                if not e or e.get("state") != _state.CLASH:
                    _state.update(user_id, iid, state=_state.CLASH, version=None)
                    result["clashes"].append(f"mcp {item.name}")
                continue
            if row is None:
                enabled = ((e or {}).get("settings") or {}).get("enabled", bool(item.data.get("enabled", False)))
                async with AsyncSessionLocal() as db:
                    await MCPRepo.create_config(db, user_id, {"name": item.name, **{k: v for k, v in values.items() if v is not None},
                                                             "enabled": enabled, "is_default": True})
                _state.update(user_id, iid, state=_state.INSTALLED, version=item.version)
                missing = [exe for exe in (item.data.get("requires") or []) if shutil.which(exe) is None]
                result["installed"].append(f"mcp {item.name}" + (f" (needs {', '.join(missing)})" if missing else ""))
                continue
            if e.get("version") != item.version or e.get("state") != _state.INSTALLED:
                async with AsyncSessionLocal() as db:
                    cfg = await MCPRepo.get_config(db, user_id, row.id)
                    await MCPRepo.update_config(db, cfg, values)
                _state.update(user_id, iid, state=_state.INSTALLED, version=item.version)
                result["updated"].append(f"mcp {item.name}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[DEFAULTS] mcp %s for user %s", item.name, user_id, exc_info=True)
            result["errors"].append(f"mcp {item.name}: {exc}")
    await _retire(user_id, "mcp", pack, result)


# ---------------------------------------------------------------------------------------------------------------------
# retiring, and telling the user
# ---------------------------------------------------------------------------------------------------------------------

async def _retire(user_id: str, kind: str, pack: _pack.Pack, result: Dict[str, Any]) -> None:
    """Defaults the pack no longer has: their rows go (a user's own copies never do), and so do their entries."""
    names = pack.names(kind)
    for iid, e in list(_state.read(user_id).items()):
        if not iid.startswith(f"{_pack.ID_PREFIX}:{kind}:"):
            continue
        name = iid.split(":", 2)[2]
        if name in names:
            continue
        try:
            if e.get("state") == _state.INSTALLED:
                await remove_row(user_id, kind, name)
            _state.remove(user_id, iid)
            result["retired"].append(f"{kind} {name}")
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"retiring {kind} {name}: {exc}")


async def remove_row(user_id: str, kind: str, name: str) -> bool:
    """Remove a default's own row (an agent or an MCP that is EVA's default, never the user's own). True when one went."""
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    if kind == "agent":
        from core.agents.registry import subagent_registry  # noqa: PLC0415
        row = await subagent_registry.get(user_id, name)
        return bool(row is not None and row.is_default and await subagent_registry.delete(user_id, name))
    if kind == "mcp":
        from core.db.repository import MCPRepo  # noqa: PLC0415
        async with AsyncSessionLocal() as db:
            cfg = await MCPRepo.get_config_by_name(db, user_id, name)
            if cfg is None or not cfg.is_default:
                return False
            await delete_mcp_fully(db, cfg)
            return True
    return False


async def delete_mcp_fully(db, cfg) -> None:
    """An MCP config and everything kept for it: its tool, resource and prompt caches, its secrets in the OS store, its pooled session."""
    from core.db.repository import MCPRepo  # noqa: PLC0415
    from core.mcp.credentials import delete_credentials  # noqa: PLC0415
    from core.mcp.session_pool import mcp_session_pool  # noqa: PLC0415
    config_id = cfg.id
    await MCPRepo.delete_tools_for_config(db, config_id)
    await MCPRepo.delete_resources_for_config(db, config_id)
    await MCPRepo.delete_prompts_for_config(db, config_id)
    delete_credentials(cfg.credential_refs)
    await MCPRepo.delete_config(db, cfg)
    mcp_session_pool.bump_generation(config_id)
    await mcp_session_pool.discard(config_id)


async def _tell_clashes(user_id: str, clashes: List[str]) -> None:
    """The user has an item of their own with a default's name: the default is not installed for them (rule a). Never raises."""
    try:
        from core.events_publisher import publish_user_event  # noqa: PLC0415
        names = ", ".join(c.split(" ", 1)[1] for c in clashes)
        await publish_user_event(user_id, "defaults.clash", "", summary=(
            f"You have your own {names}; EVA's default{'s are' if len(clashes) > 1 else ' is'} not installed. "
            "Rename yours to get it."), extra={"items": [{"kind": c.split(" ", 1)[0], "name": c.split(" ", 1)[1]} for c in clashes]})
    except Exception:  # noqa: BLE001
        logger.debug("Could not publish defaults.clash", exc_info=True)
