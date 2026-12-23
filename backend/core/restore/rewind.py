# core/restore/rewind.py
"""
Rewind and undo (TR-08), on top of the restore points (TR-09) and the one cut primitive (``view.truncate_from``).

Three modes (decisions 19 to 23 of the rewind design):

  conversation_and_changes  (default)  remove the turns AND put the files and other changes back
  conversation_only                    remove the turns, leave every change in place (the ledger tells the model what is still there)
  changes_only                         put the changes back, keep the conversation (the model gets one neutral note)

Order of a rewind: stop running work, preview, collect what must survive (the ledger), restore the changes, cut the
conversation, write the carried actions after the cut (a cut would take records written before it).

Undo exists only until the next message: the last rewind is found on the record, and once a live user message follows it
the way back is closed. Undoing puts the safety copy back, re-applies undone entities that can be re-applied, and supersedes
the rewind's own revert, so the cut turns are live again.

"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core.record import view
from core.record.backend import StreamRef, get_backend
from core import task_suggestions as _suggestions
from core.record.recorder import RecordWriter
from core.restore import effects as _effects
from core.restore import ledger as _ledger
from core.restore import service as _service
from core.restore import undo as _undo

logger = logging.getLogger(__name__)

MODE_BOTH = "conversation_and_changes"
MODE_CONVERSATION = "conversation_only"
MODE_CHANGES = "changes_only"
MODES = (MODE_BOTH, MODE_CONVERSATION, MODE_CHANGES)

MAX_NOTE_LINES = 30


class RewindError(Exception):
    """A rewind or undo that cannot be done. ``code`` is for the API (message_not_found, busy, too_late, nothing_to_undo ...)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# -- running work ---------------------------------------------------------------------------

async def stop_running_work(conversation_id: Optional[str], *, wait_seconds: float = 10.0) -> int:
    """
    Stop the executions of this conversation that are still running and wait until their tasks have finished, so the cancelled
    run's own clean-up (its rollback) cannot land after the rewind. Returns how many were stopped. Raises RewindError("busy")
    if one does not stop in time.
    """
    if not conversation_id:
        return 0
    from core.execution import execution_registry  # noqa: PLC0415
    from core.execution.models import ExecutionStatus  # noqa: PLC0415
    stopped = 0
    for _ in range(5):
        latest = execution_registry.get_latest(conversation_id)
        if latest is None or latest.status != ExecutionStatus.RUNNING:
            break
        task = getattr(latest, "task", None)
        await execution_registry.cancel_latest(conversation_id)
        stopped += 1
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=wait_seconds)
            except asyncio.TimeoutError:
                raise RewindError("busy", "the running response did not stop in time; try again") from None
            except BaseException:                            # the task's own error or cancellation is not ours to raise
                pass
    return stopped


# -- finding the last rewind -----------------------------------------------------------------

def last_rewind_marker(ref: StreamRef) -> Optional[Dict[str, Any]]:
    """
    The newest rewind that has not been undone: the `revert` record of a cut rewind (reason "rewind"), or the `effect` record
    (event "restored") of a changes-only restore. None when there is none.
    """
    sup = view._Superseded()
    for rec in get_backend().iter_records_backward(ref, resolve=False):
        kind = rec.get("kind")
        canon = rec.get("canon") or {}
        if kind == "revert":
            active = not sup.covers(rec["seq"])
            sup.feed_revert(rec)
            if active and canon.get("reason") == "rewind":
                return rec
        elif kind == "effect" and canon.get("event") == "restored" and not sup.covers(rec["seq"]):
            return rec
    return None


def rewind_state(ref: StreamRef) -> Dict[str, Any]:
    """What the frontend needs to show an Undo button: whether the last rewind can still be undone, and what it was."""
    marker = last_rewind_marker(ref)
    if marker is None:
        return {"can_undo": False}
    live_user_after = any(r["seq"] > marker["seq"] and r.get("kind") == "user" for r in view.live_records(ref))
    canon = marker.get("canon") or {}
    return {"can_undo": not live_user_after, "mode": canon.get("mode"), "restore_id": canon.get("restore_id"),
            "at": marker.get("ts"), "closed_by_a_new_message": live_user_after,
            "memory_facts_deleted": len(canon.get("memory_deleted") or [])}


# -- the rewind -------------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _leftovers(restore: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Changes a restore could not or did not put back (a skipped conflict, a failed undo): they are still in place, so they are carried."""
    if not restore:
        return []
    out: List[Dict[str, Any]] = []
    for f in restore.get("files", []):
        if f.get("status") in ("skipped", "failed"):
            out.append({"event": "carried", "carried_from": None, "tool": None, "kind": "file", "undoable": False,
                        "line": f"Changed the file {_effects.clean_value(os.path.basename(f['path']))} (not restored)",
                        "when": _now(), "still_in_place": False})
    for e in restore.get("entities", []):
        if e.get("status") != _undo.UNDONE and e.get("line"):
            out.append({"event": "carried", "carried_from": None, "tool": e.get("tool"), "kind": "entity", "undoable": False,
                        "line": f"{e['line']} (not undone)", "when": _now(), "still_in_place": False})
    return out


def _note_text(restore: Dict[str, Any]) -> str:
    lines: List[str] = []
    for f in restore.get("files", []):
        name = _effects.clean_value(os.path.basename(f["path"]))
        if f.get("status") == "restored":
            lines.append(f"Put the file {name} back as it was")
        elif f.get("status") == "deleted":
            lines.append(f"Deleted the file {name} (it was created after that point)")
    for e in restore.get("entities", []):
        if e.get("status") == _undo.UNDONE and e.get("detail"):
            lines.append(e["detail"][:1].upper() + e["detail"][1:])
    left = [f for f in restore.get("files", []) if f.get("status") in ("skipped", "failed")]
    shown = lines[:MAX_NOTE_LINES]
    text = "Changes made earlier in this conversation were undone:\n" + "\n".join(f"- {l}" for l in shown)
    if len(lines) > len(shown):
        text += f"\n- and {len(lines) - len(shown)} more"
    if left:
        text += f"\nNot put back: {len(left)} file(s) that were changed by someone else or could not be restored."
    return text


async def rewind(ref: StreamRef, *, user_id: str, to_message_id: str, mode: str = MODE_BOTH, skip_paths: Iterable[str] = (),
                 memory_choice: Optional[str] = None) -> Dict[str, Any]:
    """
    Rewind to before the turn that holds ``to_message_id``. See the module docstring for the modes. ``skip_paths`` are conflicts
    the user chose not to overwrite. ``memory_choice`` ("delete" or "keep") is what to do with memory facts learned in the
    removed turns (only used when the conversation is cut).
    """
    if mode not in MODES:
        raise RewindError("bad_mode", f"mode must be one of {', '.join(MODES)}")
    start = await asyncio.to_thread(_service.turn_start_of, ref, to_message_id)
    if start is None:
        raise RewindError("message_not_found", "that message is not in this conversation")
    from_seq = int(start["seq"])
    do_changes = mode in (MODE_BOTH, MODE_CHANGES)
    do_cut = mode in (MODE_BOTH, MODE_CONVERSATION)

    stopped = await stop_running_work(ref.conversation_id)

    # What must survive the cut is read BEFORE it (the cut supersedes it).
    carried: List[Dict[str, Any]] = []
    if do_cut:
        carried = await asyncio.to_thread(_ledger.collect_carryover, ref, from_seq, keep_changes=(mode == MODE_CONVERSATION))

    memory: Dict[str, Any] = {"deleted": [], "kept": 0}
    suggestions: List[Dict[str, Any]] = []
    # What the conversation stored in memory is a fact, not a change: it is never undone as one. With a cut the user's choice
    # decides it (below); without a cut the turns stay, so the facts they taught stay too.
    skip_tools: List[str] = ["memory_store"]
    if do_cut:
        from core.restore import memory_facts as _memory  # noqa: PLC0415
        memory = await _memory.handle(ref, from_seq, user_id=user_id, choice=memory_choice)
        # Suggest a task: a card offered in a turn that is cut away is withdrawn (an undo of this rewind opens it again)
        suggestions = await _suggestions.withdraw_for_rewind(user_id, ref.conversation_id or "", _memory.removed_execution_ids(ref, from_seq))
        await _suggestions.announce_many(user_id, suggestions, outcome="withdrawn")

    restore: Optional[Dict[str, Any]] = None
    if do_changes:
        restore = await _service.apply_restore(ref, from_seq, user_id=user_id, skip_paths=skip_paths, skip_tools=skip_tools)

    writer = RecordWriter(ref)
    extra = {"mode": mode, "restore_id": (restore or {}).get("restore_id"), "from_seq": from_seq,
             "memory_deleted": memory.get("snapshots") or [], "suggestions_withdrawn": [c["id"] for c in suggestions]}
    removed = 0
    marker_id: Optional[str] = None
    empty = False
    if do_cut:
        removed = await view.truncate_from(ref, start["id"], reason="rewind", writer=writer, extra=extra)
        await _ledger.write_carried(writer, carried + _leftovers(restore))
        empty = not any(view._is_turn_start(r) for r in view.live_records(ref))
    else:
        marker_id = await writer.event("effect", {"event": "restored", **extra})
        if restore and any(f.get("status") in ("restored", "deleted") for f in restore.get("files", [])) or \
                (restore and any(e.get("status") == _undo.UNDONE for e in restore.get("entities", []))):
            await writer.note(_note_text(restore))

    return {
        "mode": mode, "from_message_id": start["id"], "from_seq": from_seq, "messages_removed": removed,
        "stopped_executions": stopped, "restore_id": (restore or {}).get("restore_id"),
        "files": (restore or {}).get("files", []), "entities": (restore or {}).get("entities", []),
        "not_restored": (restore or {}).get("not_restored", []), "conflicts_skipped": (restore or {}).get("conflicts_skipped", []),
        "memory_facts": {"choice": memory.get("choice"), "deleted": len(memory.get("deleted") or []), "kept": memory.get("kept", 0)},
        "suggestions_withdrawn": len(suggestions), "conversation_empty": empty, "can_undo": True, "marker_id": marker_id,
    }


# -- undo ----------------------------------------------------------------------------------------

async def undo_rewind(ref: StreamRef, *, user_id: str) -> Dict[str, Any]:
    """Undo the last rewind, if no message has been sent since. Raises RewindError(nothing_to_undo | too_late)."""
    marker = await asyncio.to_thread(last_rewind_marker, ref)
    if marker is None:
        raise RewindError("nothing_to_undo", "there is no rewind to undo")
    state = await asyncio.to_thread(rewind_state, ref)
    if not state["can_undo"]:
        raise RewindError("too_late", "a message was sent after the rewind, so it can no longer be undone")
    canon = marker.get("canon") or {}
    stopped = await stop_running_work(ref.conversation_id)

    restore_result: Optional[Dict[str, Any]] = None
    if canon.get("restore_id"):
        restore_result = await _service.undo_restore(ref, canon["restore_id"], user_id=user_id)
    memory_back = 0
    if canon.get("memory_deleted"):
        from core.restore import memory_facts as _memory  # noqa: PLC0415
        memory_back = await _memory.restore(user_id, canon["memory_deleted"])
    reopened = await _suggestions.reopen_after_undo(user_id, canon.get("suggestions_withdrawn") or [])
    await _suggestions.announce_many(user_id, reopened, outcome="reopened")

    writer = RecordWriter(ref)
    revert_id = await writer.revert(from_seq=int(marker["seq"]), to_seq=view.last_seq(ref), reason="undo_rewind",
                                    extra={"undoes": marker["id"]})
    return {"undone": True, "mode": canon.get("mode"), "revert_id": revert_id, "stopped_executions": stopped,
            "files": (restore_result or {}).get("files", []), "entities": (restore_result or {}).get("entities", []),
            "memory_facts_restored": memory_back, "suggestions_reopened": len(reopened)}
