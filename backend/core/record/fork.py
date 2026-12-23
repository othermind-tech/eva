# core/record/fork.py
"""
Fork a conversation (TR-08): a new conversation that starts as a copy of this one up to a point, then goes its own way.

The new record folder is the parent's segment files up to the fork point (copy, then trim the last segment), with the blob
folder beside it (a value stored by hash is the same value in both). Sequence numbers and record ids are kept, so a compaction's
range and a message id mean the same thing in the fork. Everything else stays with the parent:

  * restore points are NOT copied, and an `effect` record copied into the fork is marked ``inherited``: a rewind in the fork
    never puts back, or undoes, what the parent did (decision 11 of the TR-07 spec);
  * daemons and agent definitions are user-level and are not copied (a fork's history just says they were created);
  * subagent lanes are not copied.

Nothing in the parent changes. The caller creates the database row and the attachment links (api/conversation_management.py).

"""

from __future__ import annotations

import json
import logging
import pathlib
import shutil
from typing import Any, Dict, List, Optional, Set

from core.record import layout, store, view
from core.record.backend import FileBackend, StreamRef, get_backend

logger = logging.getLogger(__name__)


class ForkError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def fork_point(src: StreamRef, from_message_id: str, include_turn: bool) -> Dict[str, Any]:
    """Where a fork of ``from_message_id`` ends: {"start": the turn's user record, "cut_seq": the last sequence number copied}."""
    from core.restore import service  # noqa: PLC0415
    start = service.turn_start_of(src, from_message_id)
    if start is None:
        raise ForkError("message_not_found", "that message is not in this conversation")
    live = view.live_records(src)
    later = [r["seq"] for r in live if view._is_turn_start(r) and r["seq"] > start["seq"]]
    if include_turn:
        cut = (min(later) - 1) if later else view.last_seq(src)
        next_turn_seq = min(later) if later else None            # the first turn the fork does NOT contain (None: it has them all)
    else:
        cut = int(start["seq"]) - 1
        next_turn_seq = int(start["seq"])
    if cut < 1 or not any(r["seq"] <= cut for r in live if view._is_turn_start(r)):
        raise ForkError("empty_fork", "there is nothing before that point to fork from")
    return {"start": start, "cut_seq": cut, "next_turn_seq": next_turn_seq}


def copy_record(src: StreamRef, dst_user_id: str, dst_conversation_id: str, dst_project_id: Optional[str], cut_seq: int,
                forked_from: Dict[str, Any]) -> Dict[str, Any]:
    """Write the new conversation's record folder. Returns {"folder", "records", "last_seq", "live_ids"}. Blocking."""
    backend = get_backend()
    if not isinstance(backend, FileBackend):
        raise ForkError("unsupported", "this record backend cannot fork")
    src_folder = backend.folder(src)
    dst_folder = layout.conversation_folder(dst_user_id, dst_conversation_id, dst_project_id)
    if dst_folder.exists() and any(dst_folder.iterdir()):
        raise ForkError("exists", "the new conversation already has a record")
    dst_folder.mkdir(parents=True, exist_ok=True)
    copied, last = 0, 0
    try:
        for path in store.segment_files(src_folder):
            lines = list(store.iter_lines_in(path))
            header = next((l for l in lines if l.get("header")), None)
            body = [l for l in lines if not l.get("header") and "seq" in l]
            if not body or int(body[0]["seq"]) > cut_seq:
                break                                              # this and every later segment is past the fork point
            kept = [l for l in body if int(l["seq"]) <= cut_seq]
            out_lines: List[str] = []
            if header:
                out_lines.append(store._dumps(header))
            for rec in kept:
                if rec.get("kind") == "effect":
                    canon = dict(rec.get("canon") or {})
                    canon["inherited"] = True
                    rec = {**rec, "canon": canon}
                out_lines.append(store._dumps(rec))
                last = max(last, int(rec["seq"]))
            copied += len(kept)
            store._atomic_write(dst_folder / path.name, ("\n".join(out_lines) + "\n").encode("utf-8"))
            if len(kept) < len(body):
                break
        blobs = src_folder / "blobs"
        if blobs.is_dir():
            shutil.copytree(blobs, dst_folder / "blobs", dirs_exist_ok=True)
        from datetime import datetime, timezone  # noqa: PLC0415
        store.write_meta(dst_folder, {
            "schema": store.SCHEMA_VERSION, "legacy": False, "kind": "conversation", "user_id": dst_user_id,
            "conversation_id": dst_conversation_id, "project_id": dst_project_id, "forked_from": forked_from,
            "created": datetime.now(timezone.utc).isoformat()})
    except BaseException:
        store.close_folder(dst_folder)
        shutil.rmtree(dst_folder, ignore_errors=True)
        raise
    dst_ref = StreamRef.conversation(dst_user_id, dst_conversation_id, dst_project_id)
    live_ids: Set[str] = {r["id"] for r in view.live_records(dst_ref)}
    return {"folder": str(dst_folder), "records": copied, "last_seq": last, "live_ids": live_ids}
