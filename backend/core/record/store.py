# core/record/store.py
"""
The files of a record (TR-07): a folder of append-only JSONL segments.

    0001.jsonl, 0002.jsonl, ...   one JSON object per line; the first line of a segment is a header
    blobs/{aa}/{hash}             a large field stored once, by content hash
    meta.json                     schema version, owner, project, creation time

Rules the rest of the design leans on:
  * Records are never edited. A segment is only ever appended to (the 7-day purge of superseded records, a
    later phase, is the one exception).
  * One batch (the records of one model step) is written with ONE write call and is never split across two
    segments, so a tool round stays together.
  * The file is opened, appended and closed each time. No handle is held, so deleting or moving a conversation
    folder is safe on Windows.
  * A crash can leave a torn last line. The writer cuts it off when it first opens the folder; the reader skips
    any line that is not complete JSON.
  * Managed credentials (core.security.known_secrets) are masked before anything is written.

"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

from config import settings as _settings

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_SEGMENT = re.compile(r"^(\d{4,})\.jsonl$")
_BLOB_FIELDS = ("canon", "wire")
# A user-role record of these subtypes is context the system added, not something the user said: it does not
# start a turn (a rewind goes back to a whole turn).
NON_TURN_SUBTYPES = frozenset({"attachment_context", "chat_message"})       # P-30: a message taken in a running run

_registry_lock = threading.Lock()
_logs: Dict[str, "SegmentLog"] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def segment_files(folder: pathlib.Path) -> List[pathlib.Path]:
    try:
        names = [p for p in folder.iterdir() if p.is_file() and _SEGMENT.match(p.name)]
    except OSError:
        return []
    return sorted(names, key=lambda p: int(_SEGMENT.match(p.name).group(1)))


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Blobs
# ---------------------------------------------------------------------------

def _blob_path(folder: pathlib.Path, digest: str) -> pathlib.Path:
    return folder / "blobs" / digest[:2] / digest


def read_blob(folder: pathlib.Path, digest: str) -> Any:
    """The value stored under this hash (None when the blob is missing)."""
    try:
        return json.loads(_blob_path(folder, digest).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def resolve_blobs(folder: pathlib.Path, record: Dict[str, Any]) -> Dict[str, Any]:
    """The record with every ``<field>_ref`` replaced by the stored value (a copy; the input is not changed)."""
    out = dict(record)
    for name in _BLOB_FIELDS:
        ref = out.pop(name + "_ref", None)
        if isinstance(ref, dict) and ref.get("hash"):
            out[name] = read_blob(folder, ref["hash"])
    return out


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def iter_lines_in(path: pathlib.Path) -> Iterator[Dict[str, Any]]:
    """Every complete JSON object of ONE segment, header included; an incomplete line is skipped."""
    try:
        with open(path, "rb") as handle:
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break                               # a torn last line
                try:
                    obj = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    yield obj
    except OSError:
        logger.warning("Could not read record segment %s", path, exc_info=True)


def iter_records_in(path: pathlib.Path) -> Iterator[Dict[str, Any]]:
    """The records (not the header) of ONE segment."""
    for obj in iter_lines_in(path):
        if not obj.get("header") and "seq" in obj:
            yield obj


def iter_lines(folder: pathlib.Path) -> Iterator[Dict[str, Any]]:
    """Every complete JSON object of every segment in order, headers included; incomplete lines are skipped."""
    for path in segment_files(folder):
        yield from iter_lines_in(path)


def iter_records(folder: pathlib.Path, *, resolve: bool = False, from_seq: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    """The records (not the headers) in sequence order. ``resolve`` loads blob references."""
    for obj in iter_lines(folder):
        if obj.get("header") or "seq" not in obj:
            continue
        if from_seq is not None and obj["seq"] < from_seq:
            continue
        yield resolve_blobs(folder, obj) if resolve else obj


def read_meta(folder: pathlib.Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_meta(folder: pathlib.Path, meta: Dict[str, Any]) -> None:
    _atomic_write(folder / "meta.json", _dumps(meta).encode("utf-8"))


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

class SegmentLog:
    """Append-only segments in one folder. Thread-safe; one instance per folder per process."""

    def __init__(self, folder: pathlib.Path):
        self.folder = pathlib.Path(folder)
        self._lock = threading.Lock()
        self._ready = False
        self._segment_no = 0
        self._segment_size = 0
        self._segment_records = 0
        self._next_seq = 1
        self._turn = 0

    # -- opening ------------------------------------------------------------
    def _unchanged_on_disk(self) -> bool:
        """
        Is the folder exactly as this writer left it (same newest segment, same size)? One active writer per stream is
        the rule, but a stale counter must never be able to repeat a sequence number: if anything else appended (a repair
        tool, a restore, a second process), or the folder was removed, the state is read again.
        """
        files = segment_files(self.folder)
        if self._segment_no == 0:
            return not files
        if not files or int(_SEGMENT.match(files[-1].name).group(1)) != self._segment_no:
            return False
        try:
            return files[-1].stat().st_size == self._segment_size
        except OSError:
            return False

    def _open_locked(self) -> None:
        if self._ready and self._unchanged_on_disk():
            return
        # (re)read the folder: the first use, or it changed or was removed or replaced behind our back
        self._segment_no, self._segment_size, self._segment_records = 0, 0, 0
        self._next_seq, self._turn = 1, 0
        self.folder.mkdir(parents=True, exist_ok=True)
        files = segment_files(self.folder)
        if files:
            last = files[-1]
            self._segment_no = int(_SEGMENT.match(last.name).group(1))
            self._repair_torn_tail(last)
            turn_at_start, first_seq = 0, 1
            records = users = 0
            max_seq = 0
            with open(last, "rb") as handle:
                for raw in handle:
                    try:
                        obj = json.loads(raw.decode("utf-8", errors="replace"))
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if obj.get("header"):
                        turn_at_start = int(obj.get("turn_at_start") or 0)
                        first_seq = int(obj.get("first_seq") or 1)
                        continue
                    records += 1
                    users += 1 if obj.get("kind") == "user" and obj.get("subtype") not in NON_TURN_SUBTYPES else 0
                    max_seq = max(max_seq, int(obj.get("seq") or 0))
            self._segment_records = records
            self._segment_size = last.stat().st_size
            self._next_seq = (max_seq if max_seq else first_seq - 1) + 1
            self._turn = turn_at_start + users
        self._ready = True

    @staticmethod
    def _repair_torn_tail(path: pathlib.Path) -> None:
        """A crash can leave a last line without its newline; cut the file back to the last complete line."""
        try:
            data = path.read_bytes()
        except OSError:
            return
        if not data or data.endswith(b"\n"):
            return
        cut = data.rfind(b"\n") + 1
        logger.warning("Record segment %s ended in an incomplete line; cutting %d bytes", path, len(data) - cut)
        with open(path, "r+b") as handle:
            handle.truncate(cut)

    # -- writing ------------------------------------------------------------
    def _externalise(self, record: Dict[str, Any]) -> None:
        threshold = int(_settings.TRANSCRIPT_BLOB_THRESHOLD_BYTES)
        for name in _BLOB_FIELDS:
            value = record.get(name)
            if value is None:
                continue
            text = _dumps(value)
            data = text.encode("utf-8", errors="replace")
            if len(data) <= threshold:
                continue
            digest = hashlib.sha256(data).hexdigest()
            path = _blob_path(self.folder, digest)
            if not path.exists():
                _atomic_write(path, data)
            record[name + "_ref"] = {"hash": digest, "size": len(data)}
            del record[name]

    def append(self, records: List[Dict[str, Any]], *, sync: bool = False) -> List[Dict[str, Any]]:
        """
        Write a batch. Assigns ``seq``, ``id``, ``ts`` and ``turn`` and returns the stored records. The batch goes
        into one segment with one write call.
        """
        if not records:
            return []
        from core.security import known_secrets  # noqa: PLC0415

        with self._lock:
            self._open_locked()
            stored: List[Dict[str, Any]] = []
            turn = self._turn
            seq = self._next_seq
            for original in records:
                rec = known_secrets.mask_obj(dict(original))
                if rec.get("kind") == "user" and rec.get("subtype") not in NON_TURN_SUBTYPES:
                    turn += 1
                rec["seq"] = seq
                rec["id"] = rec.get("id") or str(uuid.uuid4())          # also the id of the message a record becomes
                rec["ts"] = rec.get("ts") or _now()
                rec["turn"] = turn
                self._externalise(rec)
                stored.append({k: v for k, v in rec.items() if v is not None})
                seq += 1

            lines = [(_dumps(r) + "\n").encode("utf-8", errors="replace") for r in stored]
            payload = b"".join(lines)

            max_bytes = int(_settings.TRANSCRIPT_SEGMENT_MAX_BYTES)
            max_records = int(_settings.TRANSCRIPT_SEGMENT_MAX_RECORDS)
            new_segment = self._segment_no == 0 or (
                self._segment_records > 0
                and (self._segment_size + len(payload) > max_bytes
                     or self._segment_records + len(stored) > max_records)
            )
            header = b""
            if new_segment:
                self._segment_no += 1
                self._segment_size = 0
                self._segment_records = 0
                header = (_dumps({
                    "header": True, "schema": SCHEMA_VERSION, "segment": self._segment_no,
                    "first_seq": self._next_seq, "turn_at_start": self._turn, "ts": _now(),
                }) + "\n").encode("utf-8")
            path = self.folder / f"{self._segment_no:04d}.jsonl"
            with open(path, "ab") as handle:
                handle.write(header + payload)
                handle.flush()
                if sync:
                    os.fsync(handle.fileno())
            self._segment_size += len(header) + len(payload)
            self._segment_records += len(stored)
            self._next_seq = seq
            self._turn = turn
            return stored

    @property
    def next_seq(self) -> int:
        with self._lock:
            self._open_locked()
            return self._next_seq

    def close(self) -> None:
        """Nothing is held open; this only forgets the in-memory state so the next write re-reads the folder."""
        with self._lock:
            self._ready = False


def get_log(folder: pathlib.Path) -> SegmentLog:
    key = os.path.normcase(os.path.abspath(str(folder)))
    with _registry_lock:
        log = _logs.get(key)
        if log is None:
            log = _logs[key] = SegmentLog(pathlib.Path(folder))
        return log


def close_folder(folder: pathlib.Path) -> None:
    """Forget a folder's state (before it is moved or deleted)."""
    key = os.path.normcase(os.path.abspath(str(folder)))
    with _registry_lock:
        log = _logs.pop(key, None)
    if log is not None:
        log.close()


def close_under(folder: pathlib.Path) -> None:
    """Forget the state of every log at or under a folder (before the whole tree is deleted)."""
    prefix = os.path.normcase(os.path.abspath(str(folder)))
    with _registry_lock:
        doomed = [k for k in _logs if k == prefix or k.startswith(prefix + os.sep)]
        logs = [_logs.pop(k) for k in doomed]
    for log in logs:
        log.close()


def reset_for_tests() -> None:
    with _registry_lock:
        _logs.clear()
