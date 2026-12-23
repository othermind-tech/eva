# core/restore/service.py
"""
Previewing, applying and undoing a restore (TR-09). TR-08 (rewind, undo, fork) calls these; they do not cut the conversation.

A restore goes back to "before the turn whose user record has sequence number ``from_seq``":

  * files: for each path EVA changed in a live turn at or after ``from_seq``, the before-image of the EARLIEST such turn goes back
    (a file EVA created is deleted). A path somebody else changed since EVA last wrote it is a CONFLICT: it is listed, and the
    caller may skip it; everything that is overwritten or deleted is copied to a safety copy first.
  * other effects (daemons, agent definitions, wakeups, background processes, memory entries, RAG documents): undone in reverse
    order by their handlers (undo.py).
  * what cannot be undone (an HTTP POST, a git commit, a protected file, a file too large to save) is listed, never touched.

``preview`` changes nothing and returns the contract of the rewind dialog. ``apply_restore`` returns a ``restore_id``;
``undo_restore`` puts back what that restore changed (the safety copy, and the entities it removed).

"""

from __future__ import annotations

import asyncio
import logging
import os
import stat as _stat
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

import config.settings as _settings
from core.record import view
from core.record.backend import StreamRef
from core.restore import capture as _capture
from core.restore import effects as _effects
from core.restore import undo as _undo
from core.restore.hook import store_for
from core.restore.store import RestoreStore, hash_file, path_key

logger = logging.getLogger(__name__)

# the reasons for which a path can never be put back, as the dialog words them
NOT_RESTORED_TEXT = dict(_capture.REASON_TEXT)


def live_anchors(ref: StreamRef) -> Set[int]:
    """Sequence numbers of the user records that start a live turn."""
    return {int(r["seq"]) for r in view.live_records(ref) if view._is_turn_start(r)}


def turn_start_of(ref: StreamRef, message_id: str) -> Optional[Dict[str, Any]]:
    """
    The live user record that starts the turn holding ``message_id`` (any message, tool call or result of that turn), or None
    when the id is not a live message. This is where a rewind "to" a message cuts: whole turns only, as truncate_from does.
    """
    rec = view.get_message_record(ref, message_id)
    if rec is None:
        return None
    if view._is_turn_start(rec):
        return rec
    for earlier in view.iter_live_backward(ref):
        if earlier["seq"] <= rec["seq"] and view._is_turn_start(earlier):
            return earlier
    return rec


# -- planning (read only) ---------------------------------------------------------------

def _plan_files(ref: StreamRef, from_seq: int) -> Dict[str, Any]:
    store = store_for(ref)
    out: Dict[str, Any] = {"store": store, "items": [], "not_restored": [], "unchanged": 0}
    if store is None or not store.exists():
        return out
    rows = store.captures_from(from_seq, live_anchors(ref))
    for row in rows:
        path, state = row["path"], row["state"]
        cur_state, cur_hash = _capture.current_state(path)
        if state == "no_image":
            out["not_restored"].append({"path": path, "reason": row.get("reason"),
                                        "reason_text": NOT_RESTORED_TEXT.get(row.get("reason") or "", "no restore point"),
                                        "tool": row.get("tool")})
            continue
        if cur_state == "other":
            out["not_restored"].append({"path": path, "reason": "unreadable", "reason_text": NOT_RESTORED_TEXT["unreadable"],
                                        "tool": row.get("tool")})
            continue
        if state == "dir":
            if cur_state == "absent":
                out["items"].append({"path": path, "action": "mkdir", "conflict": False, "tool": row.get("tool"), "row": row})
            else:
                out["unchanged"] += 1
            continue
        if state == "file":
            if cur_state == "file" and cur_hash == row.get("hash"):
                out["unchanged"] += 1
                continue
            action = "restore"
        else:                                           # absent: EVA created it
            if cur_state == "absent":
                out["unchanged"] += 1
                continue
            if cur_state == "dir":
                continue                                # something else took the name; leave it
            action = "delete"
        last = store.get_last(path)
        conflict = bool(last) and (last["state"] != cur_state or (cur_state == "file" and last.get("hash") != cur_hash))
        out["items"].append({"path": path, "action": action, "conflict": conflict, "tool": row.get("tool"), "row": row,
                             "current": cur_state})
    return out


def _effect_lines(ref: StreamRef, from_seq: int) -> Dict[str, Any]:
    entities, cannot, shell = [], [], []
    scan_incomplete = False
    for rec in _effects.live_effects(ref, from_seq):
        canon = rec.get("canon") or {}
        kind = canon.get("kind")
        if canon.get("event") == "carried" or canon.get("inherited"):
            continue                     # a carried action is only a note; an inherited one belongs to the conversation this one was forked from
        if kind == "entity":
            item = {"line": canon.get("line"), "tool": canon.get("tool"), "effect_id": rec["id"]}
            (entities if canon.get("undoable") else cannot).append(item if canon.get("undoable") else canon.get("line"))
        elif kind in ("external",):
            cannot.append(canon.get("line"))
        elif kind == "unknown":
            cannot.append(canon.get("line"))
        elif kind == "shell":
            counts = canon.get("counts") or {}
            shell.append({"line": canon.get("line"), "counts": counts, "not_restored": canon.get("not_restored") or []})
            scan_incomplete = scan_incomplete or bool(canon.get("scan_truncated"))
    return {"entities": entities, "cannot_undo": [c for c in cannot if c], "shell": shell, "scan_incomplete": scan_incomplete}


def preview(ref: StreamRef, from_seq: int) -> Dict[str, Any]:
    """What a restore to before the turn at ``from_seq`` would do. Reads only. This is the rewind dialog's contract."""
    plan = _plan_files(ref, from_seq)
    lines = _effect_lines(ref, from_seq)
    files = [{"path": i["path"], "action": i["action"], "conflict": i["conflict"], "tool": i["tool"]} for i in plan["items"]]
    cannot_restore = [n for n in plan["not_restored"] if n["reason"] in (_capture.REASON_TOO_LARGE, _capture.REASON_STORE_FULL,
                                                                          _capture.REASON_DIR_TOO_BIG, _capture.REASON_FAILED)]
    return {
        "from_seq": from_seq,
        "has_changes": bool(files or lines["entities"]),
        "files": files,
        "conflicts": [f["path"] for f in files if f["conflict"]],
        "unchanged_files": plan["unchanged"],
        "not_restored": plan["not_restored"],
        "restore_points_missing": len(cannot_restore),      # the dialog says "files can no longer be restored" for these
        "entities": lines["entities"],
        "cannot_undo": lines["cannot_undo"],
        "shell_commands": lines["shell"],
        "scan_incomplete": lines["scan_incomplete"],
    }


# -- applying -----------------------------------------------------------------------------

def _read_for_safety(path: str) -> Dict[str, Any]:
    state, _digest = _capture.current_state(path)
    if state == "file":
        try:
            if os.path.getsize(path) > _settings.RESTORE_MAX_FILE_BYTES:
                return {"state": "too_large"}
            with open(path, "rb") as fh:
                data = fh.read()
            return {"state": "file", "data": data, "mode": _stat.S_IMODE(os.stat(path).st_mode)}
        except OSError as exc:
            return {"state": "unreadable", "error": str(exc)}
    return {"state": state}


def _write_file(path: str, data: bytes, mode: Optional[int]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.eva-restore-{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _apply_files(store: RestoreStore, restore_id: str, items: List[Dict[str, Any]], skip: Set[str]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for item in items:
        path, action, row = item["path"], item["action"], item["row"]
        if path_key(path) in skip:
            results.append({"path": path, "status": "skipped", "conflict": item["conflict"]})
            continue
        safety = _read_for_safety(path)
        if safety["state"] in ("too_large", "unreadable"):
            # Never overwrite what cannot be copied first.
            results.append({"path": path, "status": "skipped", "conflict": item["conflict"],
                            "reason": "the current file cannot be backed up first"})
            continue
        try:
            store.add_restore_entry(restore_id, path, safety["state"], data=safety.get("data"), mode=safety.get("mode"))
            if action == "restore":
                data = store.get_blob(row["hash"])
                if data is None:
                    results.append({"path": path, "status": "failed", "reason": "the saved content is missing"})
                    continue
                _write_file(path, data, row.get("mode"))
                store.set_last(path, "file", row["hash"], None)
                results.append({"path": path, "status": "restored", "conflict": item["conflict"]})
            elif action == "delete":
                if os.path.isfile(path) or os.path.islink(path):
                    os.remove(path)
                store.set_last(path, "absent", None, None)
                results.append({"path": path, "status": "deleted", "conflict": item["conflict"]})
            elif action == "mkdir":
                os.makedirs(path, exist_ok=True)
                results.append({"path": path, "status": "restored", "conflict": False})
        except OSError as exc:
            logger.warning("Restore of %s failed", path, exc_info=True)
            results.append({"path": path, "status": "failed", "reason": str(exc)[:200]})
    return results


async def apply_restore(ref: StreamRef, from_seq: int, *, user_id: str, skip_paths: Iterable[str] = (),
                        files: bool = True, entities: bool = True, skip_tools: Iterable[str] = ()) -> Dict[str, Any]:
    """
    Put things back to before the turn at ``from_seq``. Files and entities are independent switches (the dialog's modes).
    Returns the results and a ``restore_id`` for ``undo_restore``. Nothing here raises for one failed item.
    """
    restore_id = uuid.uuid4().hex
    skip = {path_key(p) for p in skip_paths}
    plan = await asyncio.to_thread(_plan_files, ref, from_seq) if files else {"store": store_for(ref), "items": [], "not_restored": []}
    store: Optional[RestoreStore] = plan["store"]
    if store is None:
        store_ok = False
    else:
        store_ok = True
        await asyncio.to_thread(store.new_restore, restore_id, from_seq, {})
    file_results: List[Dict[str, Any]] = []
    if files and plan["items"] and store_ok:
        file_results = await asyncio.to_thread(_apply_files, store, restore_id, plan["items"], skip)

    entity_results: List[Dict[str, Any]] = []
    if entities:
        ctx = _undo.Ctx(user_id, ref.conversation_id)
        skipped_tools = set(skip_tools)
        records = [r for r in _effects.live_effects(ref, from_seq)
                   if (r.get("canon") or {}).get("kind") == "entity" and (r.get("canon") or {}).get("undoable")
                   and (r.get("canon") or {}).get("event") != "carried" and not (r.get("canon") or {}).get("inherited")
                   and (r.get("canon") or {}).get("tool") not in skipped_tools]
        for rec in sorted(records, key=lambda r: r["seq"], reverse=True):
            canon = rec["canon"]
            outcome = await _undo.undo_effect(ctx, canon)
            entity_results.append({"effect_id": rec["id"], "tool": canon.get("tool"), "line": canon.get("line"),
                                   "status": outcome.get("status"), "detail": outcome.get("detail"),
                                   "redo": outcome.get("redo")})

    summary = {"files": [{k: v for k, v in r.items()} for r in file_results], "entities": entity_results,
               "from_seq": from_seq}
    if store_ok:
        await asyncio.to_thread(store.set_restore_status, restore_id, "done", summary)
    return {
        "restore_id": restore_id, "from_seq": from_seq,
        "files": file_results,
        "entities": [{k: v for k, v in e.items() if k != "redo"} for e in entity_results],
        "not_restored": plan.get("not_restored", []),
        "conflicts_skipped": [r["path"] for r in file_results if r["status"] == "skipped" and r.get("conflict")],
    }


# -- undoing a restore -----------------------------------------------------------------------

def _undo_files(store: RestoreStore, restore: Dict[str, Any]) -> List[Dict[str, Any]]:
    results = []
    restored = {r["path"] for r in restore["summary"].get("files", []) if r.get("status") in ("restored", "deleted")}
    for entry in restore["entries"]:
        path = entry["path"]
        if path not in restored:
            continue
        try:
            if entry["state"] == "file":
                data = store.get_blob(entry["hash"]) if entry.get("hash") else None
                if data is None:
                    results.append({"path": path, "status": "failed", "reason": "the safety copy is missing"})
                    continue
                _write_file(path, data, entry.get("mode"))
                store.set_last(path, "file", entry["hash"], None)
            elif entry["state"] == "absent":
                if os.path.isfile(path):
                    os.remove(path)
                store.set_last(path, "absent", None, None)
            else:
                continue
            results.append({"path": path, "status": "restored"})
        except OSError as exc:
            results.append({"path": path, "status": "failed", "reason": str(exc)[:200]})
    return results


async def undo_restore(ref: StreamRef, restore_id: str, *, user_id: str) -> Dict[str, Any]:
    """Put back what ``apply_restore`` changed: the files from their safety copy, and the entities it removed."""
    store = store_for(ref)
    restore = await asyncio.to_thread(store.get_restore, restore_id) if store else None
    if restore is None:
        return {"restore_id": restore_id, "status": "unknown", "files": [], "entities": []}
    if restore["status"] == "undone":
        return {"restore_id": restore_id, "status": "already_undone", "files": [], "entities": []}
    file_results = await asyncio.to_thread(_undo_files, store, restore)
    ctx = _undo.Ctx(user_id, ref.conversation_id)
    entity_results = []
    for e in reversed(restore["summary"].get("entities", [])):
        if e.get("status") == _undo.UNDONE and e.get("redo"):
            outcome = await _undo.redo_effect(ctx, e.get("tool") or "", e["redo"])
            entity_results.append({"tool": e.get("tool"), "line": e.get("line"), "status": outcome.get("status"),
                                   "detail": outcome.get("detail")})
        elif e.get("status") == _undo.UNDONE:
            entity_results.append({"tool": e.get("tool"), "line": e.get("line"), "status": _undo.UNSUPPORTED,
                                   "detail": "cannot be re-applied"})
    await asyncio.to_thread(store.set_restore_status, restore_id, "undone")
    return {"restore_id": restore_id, "status": "undone", "files": file_results, "entities": entity_results}
