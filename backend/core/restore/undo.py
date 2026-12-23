# core/restore/undo.py
"""
Undo handlers for effects that are not files (TR-09): the things EVA keeps besides the conversation.

A tool that declares ``effects = ("entity",)`` has a handler here, registered under the tool's name (a test checks that every
such tool has one). A handler has five parts:

    capture(execution, args)           what the entity looked like BEFORE the call (None when nothing is needed)
    applied(args, result)              did the call really change anything (a refused or failed call changes nothing)
    describe(execution, args, result, before)
                                        the ``effect`` record's fields: the neutral line, what changed, whether it can be undone
    undo(ctx, canon)                   put it back; returns {"status": ..., "detail": ..., "redo": {...} | None}
    redo(ctx, redo)                    reverse the undo (the safety net for "undo the rewind")

Statuses: "undone", "already_gone" (it was changed or removed by someone else), "failed", "unsupported".
An undo never raises: a failure is a status, so one stuck item cannot stop a rewind from restoring the rest.

An action that cannot be undone (stopping a process) still gets a record, with ``undoable: false``, so it is listed.

"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from core.restore.effects import clean_value

logger = logging.getLogger(__name__)

UNDONE = "undone"
GONE = "already_gone"
FAILED = "failed"
UNSUPPORTED = "unsupported"


class Ctx:
    """What an undo needs: whose it is. (An execution object is not available at rewind time.)"""

    def __init__(self, user_id: str, conversation_id: Optional[str] = None) -> None:
        self.user_id = user_id
        self.conversation_id = conversation_id


def _payload(result: Any) -> Any:
    return result.result if hasattr(result, "result") else result


def _no_error(result: Any) -> bool:
    data = _payload(result)
    return not (isinstance(data, dict) and data.get("error"))


class EntityHandler:
    tool = ""
    line: Optional[str] = None            # fallback neutral line (the tool's own effect_line is used first)

    async def capture(self, execution, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return None

    def applied(self, args: Dict[str, Any], result: Any) -> bool:
        return _no_error(result)

    def describe(self, execution, args: Dict[str, Any], result: Any, before: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return {"undoable": True, "entity": {}}

    async def undo(self, ctx: Ctx, canon: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": UNSUPPORTED, "detail": "no undo for this action"}

    async def redo(self, ctx: Ctx, redo: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": UNSUPPORTED, "detail": "cannot be re-applied"}


HANDLERS: Dict[str, EntityHandler] = {}


def register(handler: EntityHandler) -> EntityHandler:
    HANDLERS[handler.tool] = handler
    return handler


def handler_for(tool_name: str) -> Optional[EntityHandler]:
    return HANDLERS.get(tool_name)


# ---------------------------------------------------------------------------------
# daemon and subagent definitions: user-level configs keyed by name
# ---------------------------------------------------------------------------------

_DAEMON_FIELDS = ("kind", "description", "system_prompt", "trigger_message", "model", "provider", "tools", "max_steps",
                  "run_interval_seconds", "schedule_cron", "schedule_timezone", "enabled", "project_id", "event_subscriptions", "retry_on_failure", "max_retries",
                  "retry_delay_seconds", "execution_mode", "script_name")
_SCHEDULE_GROUP = {"run_interval_seconds", "schedule_cron", "schedule_timezone"}     # changed and put back together
_SUBAGENT_FIELDS = ("description", "system_prompt", "model", "provider", "tools", "max_steps", "allowed_mcp_servers",
                    "project_id", "is_default")


def _row_dict(row: Any, fields) -> Dict[str, Any]:
    return {f: getattr(row, f, None) for f in fields}


class _ConfigHandler(EntityHandler):
    """create / edit / delete of a named config (daemon or agent definition)."""

    mode = ""                  # "create" | "edit" | "delete"
    entity_type = ""
    fields: tuple = ()
    result_flag = ""           # the result key that says it happened: created / updated / deleted

    def _registry(self):
        raise NotImplementedError

    async def _get(self, user_id: str, name: str):
        return await self._registry().get(user_id, name)

    async def capture(self, execution, args):
        name = (args.get("name") or args.get("daemon_name") or "").strip()
        row = await self._get(getattr(execution, "user_id", ""), name) if name else None
        return {"name": name, "row": _row_dict(row, self.fields) if row is not None else None}

    def applied(self, args, result):
        data = _payload(result)
        return isinstance(data, dict) and bool(data.get(self.result_flag)) and not data.get("error")

    def describe(self, execution, args, result, before):
        name = (before or {}).get("name") or (args.get("name") or "").strip()
        return {"undoable": True, "entity": {"type": self.entity_type, "name": name, "mode": self.mode,
                                             "before": (before or {}).get("row")}}

    async def after_state(self, execution, args) -> Optional[Dict[str, Any]]:
        """
        P-29 (2026-12-07): what this call left, as stored (a time zone filled in, a cron line tidied). For a create, the whole row; for an
        edit, the fields the call named (a schedule field brings the whole schedule group). Removing the chat that made the change later
        compares this with the row as it is then ("changed since"), and puts back only these fields.
        """
        if self.mode not in ("create", "edit"):
            return None
        name = (args.get("name") or args.get("daemon_name") or "").strip()
        row = await self._get(getattr(execution, "user_id", ""), name) if name else None
        if row is None:
            return None
        full = _row_dict(row, self.fields)
        if self.mode == "create":
            return full
        named = {f for f in self.fields if f in args and args.get(f) is not None}
        if named & _SCHEDULE_GROUP:
            named |= _SCHEDULE_GROUP & set(self.fields)
        return {f: full.get(f) for f in sorted(named)}

    async def undo(self, ctx, canon):
        entity = canon.get("entity") or {}
        name, before = entity.get("name"), entity.get("before")
        try:
            current = await self._get(ctx.user_id, name)
            if self.mode == "create":
                if current is None:
                    return {"status": GONE, "detail": f"{self.entity_type} {name} no longer exists"}
                snapshot = _row_dict(current, self.fields)
                await self._registry().delete(ctx.user_id, name)
                return {"status": UNDONE, "detail": f"deleted the {self.entity_type} {name}", "redo": {"name": name, "row": snapshot}}
            if self.mode == "edit":
                if current is None:
                    return {"status": GONE, "detail": f"{self.entity_type} {name} no longer exists"}
                snapshot = _row_dict(current, self.fields)
                await self._registry().upsert(ctx.user_id, {"name": name, **(before or {})})
                return {"status": UNDONE, "detail": f"restored the earlier settings of {self.entity_type} {name}",
                        "redo": {"name": name, "row": snapshot}}
            # delete: bring it back (unless the name has been taken again)
            if current is not None:
                return {"status": GONE, "detail": f"a {self.entity_type} named {name} exists again; left as it is"}
            await self._registry().upsert(ctx.user_id, {"name": name, **(before or {})})
            return {"status": UNDONE, "detail": f"brought back the {self.entity_type} {name}", "redo": {"name": name, "row": None}}
        except Exception as exc:
            logger.warning("Undo of %s failed", self.tool, exc_info=True)
            return {"status": FAILED, "detail": str(exc)[:200]}

    async def redo(self, ctx, redo):
        name, row = redo.get("name"), redo.get("row")
        try:
            if row is None:
                await self._registry().delete(ctx.user_id, name)
            else:
                await self._registry().upsert(ctx.user_id, {"name": name, **row})
            return {"status": UNDONE, "detail": f"re-applied the change to {self.entity_type} {name}"}
        except Exception as exc:
            return {"status": FAILED, "detail": str(exc)[:200]}


class _DaemonHandler(_ConfigHandler):
    entity_type = "daemon"
    fields = _DAEMON_FIELDS

    def _registry(self):
        from core.daemons.registry import daemon_registry  # noqa: PLC0415
        return daemon_registry


class _SubagentHandler(_ConfigHandler):
    entity_type = "agent definition"
    fields = _SUBAGENT_FIELDS

    def _registry(self):
        from core.agents.registry import SubagentRegistry  # noqa: PLC0415
        return SubagentRegistry()


for _tool, _mode, _flag in (("create_daemon_config", "create", "created"), ("edit_daemon_config", "edit", "updated"),
                            ("delete_daemon_config", "delete", "deleted")):
    register(type(f"H_{_tool}", (_DaemonHandler,), {"tool": _tool, "mode": _mode, "result_flag": _flag})())
for _tool, _mode, _flag in (("create_subagent_config", "create", "created"), ("edit_subagent_config", "edit", "updated"),
                            ("delete_subagent_config", "delete", "deleted")):
    register(type(f"H_{_tool}", (_SubagentHandler,), {"tool": _tool, "mode": _mode, "result_flag": _flag})())


# ---------------------------------------------------------------------------------
# daemon scripts (P-05a): script_save / script_delete
# ---------------------------------------------------------------------------------

_SCRIPT_UNDO_MAX_CHARS = 64 * 1024        # a script bigger than this is not copied into the record, so its change is not undoable


class _ScriptHandler(EntityHandler):
    """save / delete of a daemon script. Undo puts the earlier text back (or removes a script the call created)."""

    mode = ""                  # "save" | "delete"
    result_flag = ""           # the result key that says it happened: saved / deleted

    async def capture(self, execution, args):
        from core.daemons.scripts import script_registry  # noqa: PLC0415
        user_id, name = getattr(execution, "user_id", ""), (args.get("name") or "").strip()
        row = await script_registry.get(user_id, name) if name else None
        text = await script_registry.read(user_id, name) if row is not None else None
        return {"name": name, "exists": row is not None, "content": text, "description": getattr(row, "description", None)}

    def applied(self, args, result):
        data = _payload(result)
        return isinstance(data, dict) and bool(data.get(self.result_flag)) and not data.get("error")

    def describe(self, execution, args, result, before):
        before = before or {}
        existed = bool(before.get("exists"))
        content = before.get("content")
        too_big = isinstance(content, str) and len(content) > _SCRIPT_UNDO_MAX_CHARS
        keep = {"content": None if too_big else content, "description": before.get("description")} if existed else None
        return {"undoable": not too_big and (existed or self.mode == "save"),
                "entity": {"type": "script", "name": before.get("name") or (args.get("name") or "").strip(),
                           "mode": self.mode, "before": keep}}

    async def _put_back(self, ctx, name, before):
        from core.daemons.scripts import script_registry  # noqa: PLC0415
        await script_registry.save(ctx.user_id, name, before.get("content") or "", before.get("description"))

    async def undo(self, ctx, canon):
        from core.daemons.scripts import ScriptError, script_registry  # noqa: PLC0415
        entity = canon.get("entity") or {}
        name, before = entity.get("name"), entity.get("before")
        try:
            current = await script_registry.read(ctx.user_id, name)
            now = {"content": current, "description": getattr(await script_registry.get(ctx.user_id, name), "description", None)}
            if self.mode == "save" and before is None:                       # the call created it: remove it
                if current is None:
                    return {"status": GONE, "detail": f"the script {name} no longer exists"}
                await script_registry.delete(ctx.user_id, name)
                return {"status": UNDONE, "detail": f"deleted the script {name}", "redo": {"name": name, "row": now}}
            if self.mode == "save":                                           # the call replaced it: put the earlier text back
                if current is None:
                    return {"status": GONE, "detail": f"the script {name} no longer exists"}
                await self._put_back(ctx, name, before)
                return {"status": UNDONE, "detail": f"restored the earlier text of the script {name}", "redo": {"name": name, "row": now}}
            if current is not None:                                           # the call deleted it: bring it back
                return {"status": GONE, "detail": f"a script named {name} exists again; left as it is"}
            await self._put_back(ctx, name, before or {})
            return {"status": UNDONE, "detail": f"brought back the script {name}", "redo": {"name": name, "row": None}}
        except ScriptError as exc:
            return {"status": FAILED, "detail": str(exc)[:200]}
        except Exception as exc:
            logger.warning("Undo of %s failed", self.tool, exc_info=True)
            return {"status": FAILED, "detail": str(exc)[:200]}

    async def redo(self, ctx, redo):
        from core.daemons.scripts import script_registry  # noqa: PLC0415
        name, row = redo.get("name"), redo.get("row")
        try:
            if row is None or row.get("content") is None:
                await script_registry.delete(ctx.user_id, name)
            else:
                await self._put_back(ctx, name, row)
            return {"status": UNDONE, "detail": f"re-applied the change to the script {name}"}
        except Exception as exc:
            return {"status": FAILED, "detail": str(exc)[:200]}


register(type("H_script_save", (_ScriptHandler,), {"tool": "script_save", "mode": "save", "result_flag": "saved"})())
register(type("H_script_delete", (_ScriptHandler,), {"tool": "script_delete", "mode": "delete", "result_flag": "deleted"})())


# ---------------------------------------------------------------------------------
# schedule_wakeup
# ---------------------------------------------------------------------------------

class _WakeupHandler(EntityHandler):
    tool = "schedule_wakeup"

    def applied(self, args, result):
        data = _payload(result)
        return isinstance(data, dict) and bool(data.get("ok")) and bool(data.get("wakeup_id"))

    def describe(self, execution, args, result, before):
        data = _payload(result)
        return {"undoable": True, "entity": {"type": "wakeup", "id": data.get("wakeup_id"), "wake_at": data.get("wake_at")}}

    async def undo(self, ctx, canon):
        wakeup_id = (canon.get("entity") or {}).get("id")
        try:
            from core.db.repository import WakeupRepo  # noqa: PLC0415
            from core.db.session import AsyncSessionLocal  # noqa: PLC0415
            async with AsyncSessionLocal() as db:
                row = await WakeupRepo.get(db, wakeup_id)
                if row is None:
                    return {"status": GONE, "detail": "the wakeup no longer exists"}
                if row.status != "pending":
                    return {"status": GONE, "detail": f"the wakeup is already {row.status}"}
                await WakeupRepo.mark_cancelled(db, wakeup_id)
            return {"status": UNDONE, "detail": "cancelled the scheduled wakeup"}
        except Exception as exc:
            logger.warning("Undo of schedule_wakeup failed", exc_info=True)
            return {"status": FAILED, "detail": str(exc)[:200]}


register(_WakeupHandler())


# ---------------------------------------------------------------------------------
# background_process
# ---------------------------------------------------------------------------------

class _ProcessHandler(EntityHandler):
    tool = "background_process"

    def applied(self, args, result):
        data = _payload(result)
        if not isinstance(data, dict) or data.get("error"):
            return False
        action = args.get("action")
        if action == "start":
            return bool(data.get("process_id")) and not data.get("already_running")
        return action == "stop"

    def describe(self, execution, args, result, before):
        data = _payload(result)
        action = args.get("action")
        if action == "start":
            return {"undoable": True, "line": "Started a background process",
                    "entity": {"type": "process", "id": data.get("process_id"), "pid": data.get("pid")}}
        return {"undoable": False, "line": "Stopped a background process", "entity": {"type": "process", "id": args.get("process_id")}}

    async def undo(self, ctx, canon):
        pid = (canon.get("entity") or {}).get("id")
        try:
            from core.shell.executor import ShellExecutor  # noqa: PLC0415
            outcome = await ShellExecutor.stop_background(pid, ctx.user_id)
            if isinstance(outcome, dict) and outcome.get("error"):
                return {"status": GONE, "detail": str(outcome["error"])[:200]}
            return {"status": UNDONE, "detail": "stopped the background process"}
        except Exception as exc:
            logger.warning("Undo of background_process failed", exc_info=True)
            return {"status": FAILED, "detail": str(exc)[:200]}


register(_ProcessHandler())


# ---------------------------------------------------------------------------------
# memory facts
# ---------------------------------------------------------------------------------

_USER_FACT_FIELDS = ("fact", "category", "slot_key", "source", "confidence", "source_conversation_id", "source_execution_id")
_AGENT_ENTRY_FIELDS = ("agent_scope_key", "entry_type", "content", "tags", "source_conversation_id", "source_execution_id",
                       "sensitive")


class _MemoryStoreHandler(EntityHandler):
    tool = "memory_store"

    def applied(self, args, result):
        data = _payload(result)
        return isinstance(data, dict) and bool(data.get("stored")) and bool(data.get("id"))

    def describe(self, execution, args, result, before):
        data = _payload(result)
        return {"undoable": True, "entity": {"type": "memory", "scope": data.get("scope"), "id": data.get("id")}}

    async def undo(self, ctx, canon):
        entity = canon.get("entity") or {}
        try:
            from core.db.repository import MemoryRepo  # noqa: PLC0415
            from core.db.session import AsyncSessionLocal  # noqa: PLC0415
            async with AsyncSessionLocal() as db:
                if entity.get("scope") == "user":
                    row = await MemoryRepo.get_user_fact(db, entity["id"], ctx.user_id)
                    snapshot = _row_dict(row, _USER_FACT_FIELDS) if row is not None else None
                    done = await MemoryRepo.delete_user_fact(db, entity["id"], ctx.user_id)
                else:
                    row = await MemoryRepo.get_agent_entry(db, entity["id"], ctx.user_id)
                    snapshot = _row_dict(row, _AGENT_ENTRY_FIELDS) if row is not None else None
                    done = await MemoryRepo.delete_agent_entry(db, entity["id"], ctx.user_id)
            if not done:
                return {"status": GONE, "detail": "the memory entry no longer exists"}
            return {"status": UNDONE, "detail": "deleted the memory entry the conversation stored",
                    "redo": {"scope": entity.get("scope"), "row": snapshot}}
        except Exception as exc:
            logger.warning("Undo of memory_store failed", exc_info=True)
            return {"status": FAILED, "detail": str(exc)[:200]}

    async def redo(self, ctx, redo):
        return await _readd_memory(ctx, redo.get("scope"), redo.get("row"))


async def _readd_memory(ctx: Ctx, scope: Optional[str], row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not row:
        return {"status": FAILED, "detail": "nothing to put back"}
    try:
        from core.db.repository import MemoryRepo  # noqa: PLC0415
        from core.db.session import AsyncSessionLocal  # noqa: PLC0415
        async with AsyncSessionLocal() as db:
            if scope == "user":
                await MemoryRepo.add_user_fact(db, ctx.user_id, row["fact"], category=row.get("category"),
                                               slot_key=row.get("slot_key"), source=row.get("source") or "manual",
                                               confidence=row.get("confidence") or 1.0,
                                               source_conversation_id=row.get("source_conversation_id"),
                                               source_execution_id=row.get("source_execution_id"))
            else:
                await MemoryRepo.add_agent_entry(
                    db, ctx.user_id, row["agent_scope_key"], row["entry_type"], row["content"], tags=row.get("tags"),
                    source_conversation_id=row.get("source_conversation_id"),
                    source_execution_id=row.get("source_execution_id"), sensitive=bool(row.get("sensitive")))
        return {"status": UNDONE, "detail": "put the memory entry back"}
    except Exception as exc:
        logger.warning("Re-adding a memory entry failed", exc_info=True)
        return {"status": FAILED, "detail": str(exc)[:200]}


class _MemoryForgetHandler(EntityHandler):
    tool = "memory_forget"

    async def capture(self, execution, args):
        entry_id = (args.get("entry_id") or "").strip()
        scope = (args.get("scope") or "user").lower()
        if not entry_id:
            return None
        from core.db.repository import MemoryRepo  # noqa: PLC0415
        from core.db.session import AsyncSessionLocal  # noqa: PLC0415
        async with AsyncSessionLocal() as db:
            if scope == "user":
                row = await MemoryRepo.get_user_fact(db, entry_id, getattr(execution, "user_id", ""))
                snap = _row_dict(row, _USER_FACT_FIELDS) if row is not None else None
            else:
                row = await MemoryRepo.get_agent_entry(db, entry_id, getattr(execution, "user_id", ""))
                snap = _row_dict(row, _AGENT_ENTRY_FIELDS) if row is not None else None
        return {"scope": scope, "row": snap}

    def applied(self, args, result):
        data = _payload(result)
        return isinstance(data, dict) and bool(data.get("deleted"))

    def describe(self, execution, args, result, before):
        return {"undoable": bool((before or {}).get("row")),
                "entity": {"type": "memory", "scope": (before or {}).get("scope"), "row": (before or {}).get("row")}}

    async def undo(self, ctx, canon):
        entity = canon.get("entity") or {}
        outcome = await _readd_memory(ctx, entity.get("scope"), entity.get("row"))
        if outcome["status"] == UNDONE:
            outcome["detail"] = "put back the memory entry the conversation deleted"
        return outcome


register(_MemoryStoreHandler())
register(_MemoryForgetHandler())


# ---------------------------------------------------------------------------------
# rag_ingest
# ---------------------------------------------------------------------------------

def _rag_filename(execution, args: Dict[str, Any]) -> str:
    label = args.get("label")
    if args.get("path"):
        from utils.workspace import resolve_path_for_user  # noqa: PLC0415
        resolved = resolve_path_for_user(getattr(execution, "user_id", None), args["path"],
                                         getattr(execution, "conversation_id", None),
                                         getattr(execution, "project_workspace", None))
        return label or os.path.basename(resolved)
    name = label or "content.txt"
    return name if "." in name else f"{name}.txt"


def _rag_ids(user_id: str, filename: str) -> List[str]:
    from config.settings import settings  # noqa: PLC0415
    from core.rag.client import get_chroma_client  # noqa: PLC0415
    collection = get_chroma_client().get_or_create_collection(name=settings.chroma.CHROMA_COLLECTION,
                                                              metadata={"hnsw:space": "cosine"})
    got = collection.get(where={"$and": [{"tenant_id": {"$eq": user_id}}, {"source_filename": {"$eq": filename}}]}, include=[])
    return list(got.get("ids") or [])


class _RagIngestHandler(EntityHandler):
    tool = "rag_ingest"

    async def capture(self, execution, args):
        import asyncio  # noqa: PLC0415
        try:
            filename = _rag_filename(execution, args)
            ids = await asyncio.to_thread(_rag_ids, getattr(execution, "user_id", ""), filename)
        except Exception:
            logger.debug("Could not read the RAG ids before an ingest", exc_info=True)
            return None
        return {"filename": filename, "before_ids": ids}

    def applied(self, args, result):
        data = _payload(result)
        return isinstance(data, dict) and bool(data.get("ok"))

    def describe(self, execution, args, result, before):
        data = _payload(result)
        name = data.get("source_filename") or (before or {}).get("filename")
        return {"undoable": before is not None, "line": f"Indexed {clean_value(name)} into the knowledge base",
                "entity": {"type": "rag_document", "filename": name, "before_ids": (before or {}).get("before_ids") or [],
                           "chunks": data.get("chunk_count")}}

    async def undo(self, ctx, canon):
        import asyncio  # noqa: PLC0415
        entity = canon.get("entity") or {}
        try:
            from config.settings import settings  # noqa: PLC0415
            from core.rag.client import get_chroma_client  # noqa: PLC0415
            ids_now = await asyncio.to_thread(_rag_ids, ctx.user_id, entity.get("filename"))
            added = [i for i in ids_now if i not in set(entity.get("before_ids") or [])]
            if not added:
                return {"status": GONE, "detail": "the indexed chunks are already gone"}
            collection = get_chroma_client().get_or_create_collection(name=settings.chroma.CHROMA_COLLECTION,
                                                                      metadata={"hnsw:space": "cosine"})
            await asyncio.to_thread(collection.delete, ids=added)
            return {"status": UNDONE, "detail": f"removed {len(added)} indexed chunk(s) of {entity.get('filename')}"}
        except Exception as exc:
            logger.warning("Undo of rag_ingest failed", exc_info=True)
            return {"status": FAILED, "detail": str(exc)[:200]}


register(_RagIngestHandler())


# ---------------------------------------------------------------------------------
# running undo
# ---------------------------------------------------------------------------------

async def undo_effect(ctx: Ctx, canon: Dict[str, Any]) -> Dict[str, Any]:
    """Undo one effect record's change. Never raises."""
    handler = handler_for(canon.get("tool") or "")
    if handler is None or not canon.get("undoable"):
        return {"status": UNSUPPORTED, "detail": "this action cannot be undone"}
    try:
        return await handler.undo(ctx, canon)
    except Exception as exc:                                 # a handler must not raise; this is the last net
        logger.warning("Undo handler %s raised", canon.get("tool"), exc_info=True)
        return {"status": FAILED, "detail": str(exc)[:200]}


async def redo_effect(ctx: Ctx, tool: str, redo: Dict[str, Any]) -> Dict[str, Any]:
    handler = handler_for(tool)
    if handler is None:
        return {"status": UNSUPPORTED, "detail": "cannot be re-applied"}
    try:
        return await handler.redo(ctx, redo)
    except Exception as exc:
        return {"status": FAILED, "detail": str(exc)[:200]}
