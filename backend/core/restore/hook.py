# core/restore/hook.py
"""
The dispatcher hook (TR-09): what happens around a tool call so a rewind can put things back.

``begin(...)`` runs after the approval gate and before the tool runs; ``run_tracked(...)`` wraps the tool's own ``run`` and
finishes the bookkeeping when it returns. The model cannot skip it (it lives in ToolDispatcher.execute_tool, which every
agent, subagent and daemon goes through).

Before:  file effects  -> a before-image of each path, once per turn (capture.py)
         entity effects -> the handler's snapshot of the entity (undo.py)
         shell effects  -> a scan of the included folders (shell_scan.py), plus the opt-in baseline
After:   an ``effect`` record per kind, saying what changed and how to undo it. A call that changed nothing leaves no record.

Failure rule (decision row 13): a capture that fails never stops the tool (the path is marked "no restore point") unless
RESTORE_STRICT is on, in which case the call is refused.

"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import config.settings as _settings
from core.record.backend import FileBackend, StreamRef, get_backend
from core.restore import capture as _capture
from core.restore import effects as _effects
from core.restore import shell_scan as _scan
from core.restore import undo as _undo
from core.restore.store import RestoreStore, hash_file

logger = logging.getLogger(__name__)


class CaptureBlocked(RuntimeError):
    """RESTORE_STRICT: the restore point could not be saved, so the call is refused."""


@dataclass
class Tracked:
    execution: Any
    tool_cls: Any
    tool_name: str
    call_id: str
    arguments: Dict[str, Any]
    kinds: tuple
    ref: Optional[StreamRef] = None
    store: Optional[RestoreStore] = None
    anchor: int = 0
    user_patterns: List[str] = field(default_factory=list)
    paths: List[str] = field(default_factory=list)
    entity_before: Optional[Dict[str, Any]] = None
    handler: Optional[_undo.EntityHandler] = None
    scan_before: Optional[_scan.Scan] = None


# -- where the turn is ------------------------------------------------------------------

def current_anchor(ref: StreamRef) -> int:
    """The sequence number of the user record that started the turn now running (0 when there is none yet)."""
    from core.record import view  # noqa: PLC0415
    for rec in view.iter_live_backward(ref):
        if view._is_turn_start(rec):
            return int(rec["seq"])
    return 0


def store_for(ref: StreamRef) -> Optional[RestoreStore]:
    """The restore store of a conversation, or None when the record backend has no folders (a hosted backend)."""
    backend = get_backend()
    if not isinstance(backend, FileBackend):
        return None
    return RestoreStore(backend.folder(ref))


def _user_patterns(execution) -> List[str]:
    try:
        from config.settings import get_user_session  # noqa: PLC0415
        return list((get_user_session(getattr(execution, "user_id", "")) or {}).get("protected_paths") or [])
    except Exception:
        return []


# -- before -------------------------------------------------------------------------------

async def begin(execution, tool_cls, tool_name: str, call_id: str, arguments: Dict[str, Any]) -> Optional[Tracked]:
    """Start tracking a call. None when there is nothing to track (no effects declared, no conversation, switched off)."""
    kinds = _effects.declared(tool_cls)
    if not kinds or not _settings.RESTORE_ENABLED or execution is None:
        return None
    user_id = getattr(execution, "user_id", None)
    conversation_id = getattr(execution, "conversation_id", None)
    if not isinstance(user_id, str) or not isinstance(conversation_id, str) or not user_id or not conversation_id:
        return None
    project_id = getattr(execution, "parent_project_id", None)
    t = Tracked(execution, tool_cls, tool_name, call_id, dict(arguments or {}), kinds)
    t.ref = StreamRef.conversation(user_id, conversation_id, project_id if isinstance(project_id, str) else None)
    t.user_patterns = _user_patterns(execution)
    nothing_to_rewind = False
    try:
        t.anchor = await asyncio.to_thread(current_anchor, t.ref)
        # No user turn on record (a daemon's run): no rewind could ever reach what was saved, so nothing is saved.
        nothing_to_rewind = t.anchor == 0
        if not nothing_to_rewind:
            t.store = await asyncio.to_thread(store_for, t.ref)
    except Exception:
        logger.warning("Could not open the restore store for %s", tool_name, exc_info=True)
        if _settings.RESTORE_STRICT and ("file" in kinds or "shell" in kinds):
            raise CaptureBlocked("the restore point could not be opened") from None
        t.store = None

    if "file" in kinds:
        try:
            t.paths = [p for p in tool_cls.effect_paths(execution, t.arguments) if p]
        except Exception:
            logger.warning("Could not work out the paths %s will change", tool_name, exc_info=True)
            t.paths = []
        if t.store is not None:
            for path in t.paths:
                try:
                    await asyncio.to_thread(
                        _capture.capture_path, t.store, t.anchor, path, tool=tool_name, call_id=call_id,
                        execution_id=getattr(execution, "execution_id", None), user_patterns=t.user_patterns)
                except Exception as exc:
                    logger.warning("Capture failed for %s", path, exc_info=True)
                    if _settings.RESTORE_STRICT:
                        raise CaptureBlocked(f"the restore point for {os.path.basename(path)} could not be saved: {exc}") from exc
                    try:
                        await asyncio.to_thread(t.store.save, t.anchor, path, "no_image", reason=_capture.REASON_FAILED,
                                                tool=tool_name, call_id=call_id)
                    except Exception:
                        pass
        elif _settings.RESTORE_STRICT and t.paths and not nothing_to_rewind:
            raise CaptureBlocked("no restore store is available")

    if "entity" in kinds:
        t.handler = _undo.handler_for(tool_name)
        if t.handler is not None:
            try:
                t.entity_before = await t.handler.capture(execution, t.arguments)
            except Exception:
                logger.warning("Could not snapshot the entity for %s", tool_name, exc_info=True)
                t.entity_before = None

    if "shell" in kinds and t.store is not None:
        roots = _scan.roots_for(execution)
        if roots:
            t.scan_before = await asyncio.to_thread(_scan.take, roots)
            if _settings.RESTORE_BASELINE_ENABLED:
                await asyncio.to_thread(_scan.update_baseline, t.store, t.scan_before)
    return t


# -- around the tool ----------------------------------------------------------------------

async def run_tracked(t: Optional[Tracked], tool_instance, args: Dict[str, Any]):
    """Run the tool and finish the bookkeeping. With no tracking this is exactly ``tool_instance.run(args)``."""
    if t is None:
        return await tool_instance.run(args)
    try:
        raw = await tool_instance.run(args)
    except BaseException:
        _refresh_sync(t)                              # a tool that failed half way may still have changed a file
        raise
    try:
        await finish(t, raw)
    except Exception:
        logger.warning("Restore bookkeeping failed after %s", t.tool_name, exc_info=True)
    return raw


def _payload(result: Any) -> Any:
    return result.result if hasattr(result, "result") else result


def _result_ok(result: Any) -> bool:
    data = _payload(result)
    return not (isinstance(data, dict) and data.get("error"))


def _refresh_sync(t: Tracked) -> None:
    """Remember what each captured path holds now (so a later restore can tell when somebody else changed it)."""
    if t.store is None:
        return
    try:
        for row in t.store.manifest(anchors=[t.anchor]):
            if row.get("call_id") == t.call_id and row["state"] in ("file", "absent"):
                _capture.refresh_last_state(t.store, row["path"], t.anchor, user_patterns=t.user_patterns)
        for path in t.paths:
            if os.path.isfile(path):
                _capture.refresh_last_state(t.store, path, t.anchor, user_patterns=t.user_patterns)
    except Exception:
        logger.debug("Could not refresh the last-known state", exc_info=True)


def _file_effect(t: Tracked) -> Optional[Dict[str, Any]]:
    """The file part of the effect: only the paths this call really changed (or could not save and cannot restore)."""
    rows = [r for r in t.store.manifest(anchors=[t.anchor]) if r.get("call_id") == t.call_id]
    changed: List[Dict[str, Any]] = []
    for row in rows:
        path = row["path"]
        before = row["state"]
        now_state, now_hash = _capture.current_state(path)
        if before == "file":
            was = row.get("hash")
            if now_state == "file" and now_hash == was:
                continue                                # untouched
            action = "deleted" if now_state == "absent" else "changed"
        elif before == "absent":
            if now_state == "absent":
                continue
            action = "created"
        elif before == "dir":
            continue                                    # folders are described by their files
        else:                                           # no_image: it may have changed, and cannot be restored
            action = "changed" if now_state != "absent" else "deleted"
        changed.append({"path": path, "before": before, "reason": row.get("reason"), "action": action})
    if not changed:
        return None
    restorable = [c for c in changed if c["before"] in ("file", "absent")]
    if len(changed) == 1:
        c = changed[0]
        verb = {"created": "Created", "deleted": "Deleted"}.get(c["action"], "Changed")
        line = f"{verb} the file {_effects.clean_value(os.path.basename(c['path']))}"
    else:
        line = f"Changed {len(changed)} files"
    return {"kind": "file", "undoable": bool(restorable), "line": line, "paths": changed[:200]}


async def finish(t: Tracked, raw: Any) -> None:
    ok = _result_ok(raw)
    t_args = t.arguments
    base = {"event": "done", "call_id": t.call_id, "tool": t.tool_name, "anchor_seq": t.anchor}

    if "file" in t.kinds and t.store is not None:
        await asyncio.to_thread(_refresh_sync, t)
        change = await asyncio.to_thread(_file_effect, t)
        if change:
            await _effects.record_effect(t.execution, {**base, **change})

    if "entity" in t.kinds and t.handler is not None and ok and t.handler.applied(t_args, raw):
        info = t.handler.describe(t.execution, t_args, raw, t.entity_before)
        if hasattr(t.handler, "after_state") and isinstance(info.get("entity"), dict):
            try:                                     # P-29: what the call left, for "changed since" and a narrow put-back later
                after = await t.handler.after_state(t.execution, t_args)
                if after is not None:
                    info["entity"]["set"] = after
            except Exception:  # noqa: BLE001
                pass
        line = info.pop("line", None) or _effects.render_line(getattr(t.tool_cls, "effect_line", None), t_args, tool_name=t.tool_name)
        await _effects.record_effect(t.execution, {**base, "kind": "entity", "line": line, **info})

    if "external" in t.kinds and ok:
        await _effects.record_effect(t.execution, {
            **base, "kind": "external", "undoable": False,
            "line": _effects.render_line(getattr(t.tool_cls, "effect_line", None), t_args, tool_name=t.tool_name)})

    if "unknown" in t.kinds:
        await _effects.record_effect(t.execution, {**base, "kind": "unknown", "undoable": False,
                                                   "line": "Called the external tool " + _effects.clean_value(t.tool_name)})

    if "shell" in t.kinds and t.store is not None and t.scan_before is not None:
        await _finish_shell(t, base)


async def _finish_shell(t: Tracked, base: Dict[str, Any]) -> None:
    after = await asyncio.to_thread(_scan.take, t.scan_before.roots)
    change = _scan.diff(t.scan_before, after)
    line = _effects.render_line(getattr(t.tool_cls, "effect_line", None), t.arguments, tool_name=t.tool_name)
    canon: Dict[str, Any] = {**base, "kind": "shell", "line": line, "undoable": False,
                             "scan_truncated": bool(t.scan_before.truncated or after.truncated)}
    if change:
        outcome = await asyncio.to_thread(
            _scan.record_changes, t.store, t.anchor, change, tool=t.tool_name, call_id=t.call_id,
            execution_id=getattr(t.execution, "execution_id", None), user_patterns=t.user_patterns)
        # remember what the command left, so a restore can tell a later change by someone else
        for path in (change.created + change.modified)[:500]:
            await asyncio.to_thread(_capture.refresh_last_state, t.store, path, t.anchor, user_patterns=t.user_patterns)
        for path in change.deleted[:500]:
            await asyncio.to_thread(t.store.set_last, path, "absent", None, t.anchor)
        canon.update({
            "undoable": bool(outcome["created"] or outcome["restorable"]),
            "counts": {"created": len(change.created), "modified": len(change.modified), "deleted": len(change.deleted)},
            "created": outcome["created"][:50], "restorable": outcome["restorable"][:50],
            "not_restored": outcome["not_restored"][:50],
        })
    elif not canon["scan_truncated"]:
        canon["no_file_changes"] = True
    await _effects.record_effect(t.execution, canon)
