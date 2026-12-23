# core/record/backend.py
"""
The storage interface of the record (TR-07, phase 2).

Everything that reads or writes a transcript goes through ONE backend: the writer, the view layer, the history builder,
rewind, the API. Nothing outside this package opens a path. The local backend keeps a folder of append-only JSONL
segments (layout.py, store.py); a hosted backend (rows and blobs) can implement the same methods later, which is why
hosting, all or part, stays possible without touching a caller.

A transcript is addressed by a StreamRef, never by a path:
    conversation   a conversation (its project may be unknown, it is found)
    daemon_run     one run of a daemon
    lane           a subagent invocation inside a conversation or a daemon run

Rules every backend keeps (the file one is the reference):
  * append-only: records are written once, with a sequence number that never repeats; nothing is edited in place;
  * a batch is atomic with respect to other batches of the same stream and is never split;
  * one active writer per stream (no merging of two writers continuing the same conversation);
  * reads see complete records only (a torn last line is not a record).

"""

from __future__ import annotations

import os
import pathlib
import threading
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core.record import layout, store


@dataclass(frozen=True)
class StreamRef:
    kind: str                                   # "conversation" | "daemon_run" | "lane"
    user_id: str
    conversation_id: Optional[str] = None
    project_id: Optional[str] = None            # a hint for a conversation; the real place is found
    daemon_id: Optional[str] = None
    run_id: Optional[str] = None
    lane_id: Optional[str] = None
    parent: Optional["StreamRef"] = None        # a lane's parent stream

    @staticmethod
    def conversation(user_id: str, conversation_id: str, project_id: Optional[str] = None) -> "StreamRef":
        return StreamRef("conversation", user_id, conversation_id=conversation_id, project_id=project_id)

    @staticmethod
    def daemon_run(user_id: str, daemon_id: str, run_id: str) -> "StreamRef":
        return StreamRef("daemon_run", user_id, daemon_id=daemon_id, run_id=run_id)

    def lane(self, lane_id: str) -> "StreamRef":
        return StreamRef("lane", self.user_id, conversation_id=self.conversation_id, lane_id=lane_id, parent=self)


class RecordBackend:
    """The interface. Methods raise NotImplementedError here; see FileBackend for the reference behaviour."""

    def append(self, ref: StreamRef, records: List[Dict[str, Any]], *, meta: Optional[Dict[str, Any]] = None,
               sync: bool = False) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def iter_records(self, ref: StreamRef, *, resolve: bool = False, from_seq: Optional[int] = None) -> Iterator[Dict[str, Any]]:
        raise NotImplementedError

    def iter_records_backward(self, ref: StreamRef, *, resolve: bool = False) -> Iterator[Dict[str, Any]]:
        """Newest first. Reads whole segments from the newest, so a caller that stops early reads little."""
        raise NotImplementedError

    def find(self, ref: StreamRef, record_id: str, *, resolve: bool = False) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def seq_of(self, ref: StreamRef, record_id: str) -> Optional[int]:
        raise NotImplementedError

    def list_lanes(self, ref: StreamRef) -> List[str]:
        raise NotImplementedError

    def lane_times(self, ref: StreamRef) -> Dict[str, float]:
        """When each lane was created (epoch seconds), without reading any record: how a list of delegations is put in order."""
        raise NotImplementedError

    def lane_signature(self, ref: StreamRef) -> Optional[Any]:
        """Something that changes whenever the lane's records change (None: this backend cannot say, so nothing about it is cached)."""
        return None

    def exists(self, ref: StreamRef) -> bool:
        raise NotImplementedError

    def read_meta(self, ref: StreamRef) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def read_aux(self, ref: StreamRef, name: str) -> Optional[str]:
        """A small derived text kept beside a stream (a cache). Not a record: it can always be rebuilt."""
        raise NotImplementedError

    def write_aux(self, ref: StreamRef, name: str, text: str) -> None:
        raise NotImplementedError

    def move_conversation(self, user_id: str, conversation_id: str, project_id: str) -> bool:
        raise NotImplementedError

    def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        raise NotImplementedError

    def delete_all_conversations(self, user_id: str) -> None:
        raise NotImplementedError


class FileBackend(RecordBackend):
    """Folders of append-only JSONL segment files (see layout.py and store.py)."""

    def __init__(self) -> None:
        self._index_lock = threading.Lock()
        self._index: Dict[str, Tuple[Tuple, Dict[str, int]]] = {}     # folder -> (signature, {record id: seq})

    # -- addressing ----------------------------------------------------------
    def folder(self, ref: StreamRef) -> pathlib.Path:
        if ref.kind == "conversation":
            return layout.conversation_folder(ref.user_id, ref.conversation_id, ref.project_id)
        if ref.kind == "daemon_run":
            return layout.daemon_run_folder(ref.user_id, ref.daemon_id, ref.run_id)
        if ref.kind == "lane":
            return layout.lane_folder(self.folder(ref.parent), ref.lane_id)
        raise ValueError(f"unknown stream kind: {ref.kind}")

    @staticmethod
    def default_meta(ref: StreamRef) -> Dict[str, Any]:
        if ref.kind == "conversation":
            return {"kind": "conversation", "user_id": ref.user_id, "conversation_id": ref.conversation_id,
                    "project_id": ref.project_id}
        if ref.kind == "daemon_run":
            return {"kind": "daemon_run", "user_id": ref.user_id, "daemon_id": ref.daemon_id, "run_id": ref.run_id}
        return {"kind": "lane", "user_id": ref.user_id, "conversation_id": ref.conversation_id, "lane": ref.lane_id}

    # -- writing -------------------------------------------------------------
    def append(self, ref, records, *, meta=None, sync=False):
        from datetime import datetime, timezone  # noqa: PLC0415
        folder = self.folder(ref)
        if not (folder / "meta.json").exists() and store.read_meta(folder) is None:
            store.write_meta(folder, {
                "schema": store.SCHEMA_VERSION, "created": datetime.now(timezone.utc).isoformat(),
                "legacy": False, **(meta or self.default_meta(ref)),
            })
        return store.get_log(folder).append(records, sync=sync)

    # -- reading -------------------------------------------------------------
    def iter_records(self, ref, *, resolve=False, from_seq=None):
        return store.iter_records(self.folder(ref), resolve=resolve, from_seq=from_seq)

    def iter_records_backward(self, ref, *, resolve=False):
        folder = self.folder(ref)
        for path in reversed(store.segment_files(folder)):
            rows = [r for r in store.iter_records_in(path) if not r.get("header") and "seq" in r]
            for rec in reversed(rows):
                yield store.resolve_blobs(folder, rec) if resolve else rec

    def _signature(self, folder: pathlib.Path) -> Tuple:
        sig = []
        for p in store.segment_files(folder):
            try:
                st = p.stat()
                sig.append((p.name, st.st_size, st.st_mtime_ns))
            except OSError:
                continue
        return tuple(sig)

    def _ids(self, folder: pathlib.Path) -> Dict[str, int]:
        key = os.path.normcase(os.path.abspath(str(folder)))
        sig = self._signature(folder)
        with self._index_lock:
            cached = self._index.get(key)
            if cached is not None and cached[0] == sig:
                return cached[1]
        ids = {r["id"]: r["seq"] for r in store.iter_records(folder) if r.get("id")}
        with self._index_lock:
            self._index[key] = (sig, ids)
        return ids

    def find(self, ref, record_id, *, resolve=False):
        folder = self.folder(ref)
        seq = self._ids(folder).get(record_id)
        if seq is None:
            return None
        for rec in store.iter_records(folder, resolve=resolve, from_seq=seq):
            if rec["seq"] == seq:
                return rec
            break
        return None

    def seq_of(self, ref: StreamRef, record_id: str) -> Optional[int]:
        return self._ids(self.folder(ref)).get(record_id)

    def list_lanes(self, ref):
        """The ids of the subagent lanes under a conversation or a daemon run (the folder names), oldest name first."""
        try:
            lanes = self.folder(ref) / "lanes"
            return sorted(p.name for p in lanes.iterdir() if p.is_dir())
        except OSError:
            return []

    def lane_times(self, ref):
        out: Dict[str, float] = {}
        try:
            for p in (self.folder(ref) / "lanes").iterdir():
                if not p.is_dir():
                    continue
                st = p.stat()
                born = getattr(st, "st_birthtime", None)
                if born is None and os.name == "nt":
                    born = st.st_ctime                        # creation time on Windows
                out[p.name] = float(born if born is not None else st.st_mtime)
        except OSError:
            pass
        return out

    def lane_signature(self, ref):
        folder = self.folder(ref)
        return (os.path.normcase(os.path.abspath(str(folder))), self._signature(folder))

    def exists(self, ref):
        return bool(store.segment_files(self.folder(ref)))

    def read_meta(self, ref):
        return store.read_meta(self.folder(ref))

    def read_aux(self, ref, name):
        try:
            return (self.folder(ref) / "aux" / layout.safe_name(name)).read_text(encoding="utf-8")
        except OSError:
            return None

    def write_aux(self, ref, name, text):
        store._atomic_write(self.folder(ref) / "aux" / layout.safe_name(name), text.encode("utf-8"))

    # -- moving and removing ------------------------------------------------
    def move_conversation(self, user_id, conversation_id, project_id):
        return layout.move_conversation_to_project(user_id, conversation_id, project_id) is not None

    def delete_conversation(self, user_id, conversation_id):
        return layout.delete_conversation(user_id, conversation_id)

    def delete_all_conversations(self, user_id):
        layout.delete_all_conversations(user_id)


_backend: RecordBackend = FileBackend()


def get_backend() -> RecordBackend:
    return _backend


def set_backend(backend: RecordBackend) -> RecordBackend:
    """Replace the backend (a hosted one, or a test double). Returns the previous one."""
    global _backend
    previous, _backend = _backend, backend
    return previous
