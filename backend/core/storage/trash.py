# core/storage/trash.py
"""
P-21: the cleaner's trash.

What the cleaner removes and that cannot be made again goes here first, and stays for a while (``CLEANUP_TRASH_DAYS``, 7 by
default) so that a mistake can be undone. Only what the cleaner cleans comes here: deleting a chat stays permanent.

One folder per trashed item, under the app-data root (``TRASH_DIR``, next to the transcripts, out of the agent's reach):

    {trash}/{user}/{item id}/meta.json     what it is, how big, when it goes, where it came from, and anything a restore needs
    {trash}/{user}/{item id}/payload/{n}/  the moved folders and files, one slot each
    {trash}/{user}/last_purge.json         the result of the last automatic purge, for a screen to show when it opens
    {trash}/cleanup_log.jsonl              what the cleaner did, capped, one line each, never a path

Rules: a move is rolled back if it fails half way; a restore never overwrites (a path that exists again is a conflict) and only
goes back under EVA's own roots; an expired item is removed by the purge; the user can remove one item or the whole trash at
any time. Everything here is blocking disk work: the API runs it in a worker thread.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import shutil
import stat
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.storage import usage

logger = logging.getLogger(__name__)

_ID = re.compile(r"^[0-9a-f]{32}$")
_lock = threading.RLock()


class TrashError(Exception):
    """Something the trash could not do. ``code`` is for a client, ``message`` is for a person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class NotFound(TrashError):
    def __init__(self):
        super().__init__("not_found", "That item is not in the trash (it may have been removed or have expired).")


class Conflict(TrashError):
    def __init__(self, message: str = "Something with the same name is in the way, so it was not put back."):
        super().__init__("conflict", message)


@dataclass
class TrashEntry:
    id: str
    user_id: str
    kind: str
    title: str
    bytes: int
    files: int
    trashed_at: float
    expires_at: float
    moves: List[Dict[str, Any]] = field(default_factory=list)        # {"slot": int, "name": str, "original": str}
    extra: Dict[str, Any] = field(default_factory=dict)              # what a restore of this kind needs (never shown)

    def to_json(self) -> Dict[str, Any]:
        return {"id": self.id, "user_id": self.user_id, "kind": self.kind, "title": self.title, "bytes": self.bytes, "files": self.files,
                "trashed_at": self.trashed_at, "expires_at": self.expires_at, "moves": self.moves, "extra": self.extra}

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> "TrashEntry":
        return cls(id=str(data["id"]), user_id=str(data["user_id"]), kind=str(data["kind"]), title=str(data.get("title") or ""),
                   bytes=int(data.get("bytes") or 0), files=int(data.get("files") or 0), trashed_at=float(data["trashed_at"]),
                   expires_at=float(data["expires_at"]), moves=list(data.get("moves") or []), extra=dict(data.get("extra") or {}))


# ---------------------------------------------------------------------------------------------------------------------
# places
# ---------------------------------------------------------------------------------------------------------------------

def root() -> pathlib.Path:
    from config.settings import TRASH_DIR  # noqa: PLC0415
    return pathlib.Path(TRASH_DIR)


def _safe(name: str) -> str:
    from core.record.layout import safe_name  # noqa: PLC0415
    return safe_name(name)


def user_dir(user_id: str) -> pathlib.Path:
    return root() / _safe(user_id)


def _entry_dir(user_id: str, item_id: str) -> pathlib.Path:
    if not _ID.match(str(item_id or "")):
        raise NotFound()
    return user_dir(user_id) / item_id


# ---------------------------------------------------------------------------------------------------------------------
# removing from disk, the careful way (Windows keeps read-only files from being removed)
# ---------------------------------------------------------------------------------------------------------------------

def _on_rm_error(func, path, exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        raise


def remove_path(path: pathlib.Path) -> None:
    """Remove a file, a folder tree or a link, without following links. Raises OSError when it cannot."""
    if path.is_symlink() or usage._is_link(_PathEntry(path)):
        try:
            os.unlink(path)
        except OSError:
            os.rmdir(path)                          # a junction
    elif path.is_dir():
        shutil.rmtree(path, onerror=_on_rm_error)
    elif path.exists():
        try:
            os.unlink(path)
        except PermissionError:
            os.chmod(path, stat.S_IWRITE)
            os.unlink(path)


class _PathEntry:
    def __init__(self, p: pathlib.Path):
        self._p = p

    def is_symlink(self) -> bool:
        return self._p.is_symlink()

    def stat(self, follow_symlinks: bool = True):
        return os.stat(self._p, follow_symlinks=follow_symlinks)


def measure(path: pathlib.Path) -> Tuple[int, int]:
    """(bytes, files) of a file or a folder tree; a link counts as nothing."""
    try:
        if path.is_file() and not path.is_symlink():
            return path.stat().st_size, 1
        if path.is_dir():
            m = usage.measure_tree(path, usage.Budget(max_entries=50_000_000, max_seconds=3600))
            return m.bytes, m.files
    except OSError:
        pass
    return 0, 0


def _inside(path: pathlib.Path, roots: Iterable[pathlib.Path]) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    for r in roots:
        try:
            resolved.relative_to(pathlib.Path(r).resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


# ---------------------------------------------------------------------------------------------------------------------
# the trash
# ---------------------------------------------------------------------------------------------------------------------

def _write_meta(folder: pathlib.Path, entry: TrashEntry) -> None:
    tmp = folder / "meta.json.tmp"
    tmp.write_text(json.dumps(entry.to_json(), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, folder / "meta.json")


def add(user_id: str, kind: str, title: str, sources: Iterable[pathlib.Path], extra: Optional[Dict[str, Any]] = None,
        now: Optional[float] = None, days: Optional[int] = None, allow_empty: bool = False) -> TrashEntry:
    """
    Move ``sources`` (folders and files) into the trash as one item. All or nothing: a failure part-way puts back what was moved.
    Raises TrashError("move_failed") when it could not. ``allow_empty``: an item with nothing to move is allowed (a chat that never
    had a folder still has a row to bring back).
    """
    from config.settings import CLEANUP_TRASH_DAYS  # noqa: PLC0415
    now = time.time() if now is None else now
    keep_days = CLEANUP_TRASH_DAYS if days is None else days
    sources = [pathlib.Path(s) for s in sources if pathlib.Path(s).exists() or pathlib.Path(s).is_symlink()]
    if not sources and not allow_empty:
        raise TrashError("nothing_to_move", "There was nothing left to move.")
    item_id = uuid.uuid4().hex
    folder = _entry_dir(user_id, item_id)
    total_b = total_f = 0
    moves: List[Dict[str, Any]] = []
    with _lock:
        (folder / "payload").mkdir(parents=True, exist_ok=True)
        moved: List[Tuple[pathlib.Path, pathlib.Path]] = []
        try:
            for slot, src in enumerate(sources):
                b, f = measure(src)
                dest_dir = folder / "payload" / str(slot)
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = dest_dir / src.name
                shutil.move(str(src), str(dest))
                moved.append((src, dest))
                total_b += b
                total_f += f
                moves.append({"slot": slot, "name": src.name, "original": str(src)})
            entry = TrashEntry(item_id, str(user_id), kind, title, total_b, total_f, now, now + keep_days * 86400, moves, dict(extra or {}))
            _write_meta(folder, entry)
        except Exception as exc:  # noqa: BLE001 -- put back whatever was moved
            for src, dest in reversed(moved):
                try:
                    shutil.move(str(dest), str(src))
                except Exception:  # noqa: BLE001
                    logger.error("Trash: could not put %s back after a failed move; it is kept in the trash folder", src.name, exc_info=True)
            try:
                if not any((folder / "payload").rglob("*")):
                    shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                pass
            raise TrashError("move_failed", "It could not be moved to the trash, so nothing was changed.") from exc
    return entry


def get(user_id: str, item_id: str) -> TrashEntry:
    folder = _entry_dir(user_id, item_id)
    meta = folder / "meta.json"
    try:
        entry = TrashEntry.from_json(json.loads(meta.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError):
        raise NotFound()
    if entry.user_id != str(user_id):
        raise NotFound()
    return entry


def list_entries(user_id: str) -> List[TrashEntry]:
    out: List[TrashEntry] = []
    try:
        folders = [p for p in user_dir(user_id).iterdir() if p.is_dir() and _ID.match(p.name)]
    except OSError:
        return []
    for folder in folders:
        try:
            out.append(TrashEntry.from_json(json.loads((folder / "meta.json").read_text(encoding="utf-8"))))
        except (OSError, ValueError, KeyError):
            logger.warning("Trash: an item with unreadable details was skipped")
    return sorted(out, key=lambda e: e.trashed_at, reverse=True)


def total_bytes(user_id: str) -> int:
    return sum(e.bytes for e in list_entries(user_id))


def restore(user_id: str, item_id: str, allowed_roots: Iterable[pathlib.Path]) -> TrashEntry:
    """
    Put an item back where it came from. Refuses (Conflict) when anything is in the way, and never puts anything outside
    ``allowed_roots``. All or nothing. Returns the entry (a caller may have more to restore, such as a database row).
    """
    roots = [pathlib.Path(r) for r in allowed_roots]
    with _lock:
        entry = get(user_id, item_id)
        folder = _entry_dir(user_id, item_id)
        plan: List[Tuple[pathlib.Path, pathlib.Path]] = []
        for move in entry.moves:
            original = pathlib.Path(move["original"])
            if not _inside(original, roots):
                raise TrashError("outside_roots", "That item came from somewhere EVA no longer manages, so it was not put back.")
            if original.exists() or original.is_symlink():
                raise Conflict()
            plan.append((folder / "payload" / str(move["slot"]) / str(move["name"]), original))
        done: List[Tuple[pathlib.Path, pathlib.Path]] = []
        try:
            for src, original in plan:
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(original))
                done.append((src, original))
        except Exception as exc:  # noqa: BLE001
            for src, original in reversed(done):
                try:
                    shutil.move(str(original), str(src))
                except Exception:  # noqa: BLE001
                    logger.error("Trash: could not undo a partly done restore", exc_info=True)
            raise TrashError("restore_failed", "It could not be put back, so nothing was changed.") from exc
        shutil.rmtree(folder, ignore_errors=True)
    return entry


def remove(user_id: str, item_id: str) -> TrashEntry:
    """Delete one item from the trash for good."""
    with _lock:
        entry = get(user_id, item_id)
        folder = _entry_dir(user_id, item_id)
        try:
            remove_path(folder)
        except OSError as exc:
            raise TrashError("remove_failed", "It could not be removed from the trash (a file may be in use).") from exc
    return entry


def empty(user_id: str) -> Dict[str, int]:
    """Delete everything in this user's trash. {removed, bytes, failed}."""
    removed = freed = failed = 0
    for entry in list_entries(user_id):
        try:
            remove(user_id, entry.id)
            removed += 1
            freed += entry.bytes
        except TrashError:
            failed += 1
    return {"removed": removed, "bytes": freed, "failed": failed}


# ---------------------------------------------------------------------------------------------------------------------
# the purge of what has expired
# ---------------------------------------------------------------------------------------------------------------------

def find_expired(now: Optional[float] = None) -> Dict[str, List[TrashEntry]]:
    """{user id: expired items} across every user's trash."""
    now = time.time() if now is None else now
    out: Dict[str, List[TrashEntry]] = {}
    try:
        users = [p for p in root().iterdir() if p.is_dir()]
    except OSError:
        return out
    for u in users:
        expired: List[TrashEntry] = []
        try:
            folders = [p for p in u.iterdir() if p.is_dir() and _ID.match(p.name)]
        except OSError:
            continue
        for folder in folders:
            try:
                entry = TrashEntry.from_json(json.loads((folder / "meta.json").read_text(encoding="utf-8")))
            except (OSError, ValueError, KeyError):
                continue
            if entry.expires_at <= now:
                expired.append(entry)
        if expired:
            out[expired[0].user_id] = expired
    return out


def purge_entries(user_id: str, entries: Iterable[TrashEntry], now: Optional[float] = None) -> Dict[str, Any]:
    """Remove these items and remember the result as the user's last purge. {at, items, bytes, failed}."""
    items = freed = failed = 0
    for entry in entries:
        try:
            remove(user_id, entry.id)
            items += 1
            freed += entry.bytes
        except TrashError:
            failed += 1
    result = {"at": time.time() if now is None else now, "items": items, "bytes": freed, "failed": failed}
    try:
        user_dir(user_id).mkdir(parents=True, exist_ok=True)
        (user_dir(user_id) / "last_purge.json").write_text(json.dumps(result), encoding="utf-8")
    except OSError:
        logger.warning("Trash: the result of the purge could not be saved", exc_info=True)
    return result


def last_purge(user_id: str) -> Optional[Dict[str, Any]]:
    try:
        return json.loads((user_dir(user_id) / "last_purge.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------------------------------
# the cleaner's own log (what was done, never where)
# ---------------------------------------------------------------------------------------------------------------------

def _log_path() -> pathlib.Path:
    return root() / "cleanup_log.jsonl"


def log(user_id: str, action: str, kind: str, *, bytes: int = 0, files: int = 0, ok: bool = True, note: str = "",
        now: Optional[float] = None) -> None:
    """Add one line to the log; the log keeps the newest ``CLEANUP_LOG_MAX_ENTRIES`` lines. Never raises."""
    from config.settings import CLEANUP_LOG_MAX_ENTRIES  # noqa: PLC0415
    line = json.dumps({"at": time.time() if now is None else now, "user_id": str(user_id), "action": action, "kind": kind,
                       "bytes": int(bytes), "files": int(files), "ok": bool(ok), "note": note[:200]}, ensure_ascii=False)
    try:
        with _lock:
            path = _log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            if path.stat().st_size > max(CLEANUP_LOG_MAX_ENTRIES, 1) * 100:        # a line is never shorter than ~100 bytes: only count lines then
                lines = path.read_text(encoding="utf-8").splitlines()
                if len(lines) > CLEANUP_LOG_MAX_ENTRIES:
                    path.write_text("\n".join(lines[-CLEANUP_LOG_MAX_ENTRIES:]) + "\n", encoding="utf-8")
    except OSError:
        logger.warning("Trash: the cleanup log could not be written", exc_info=True)


def read_log(user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    """The newest lines of this user's part of the log, newest first."""
    out: List[Dict[str, Any]] = []
    try:
        for raw in reversed(_log_path().read_text(encoding="utf-8").splitlines()):
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if rec.get("user_id") == str(user_id):
                rec.pop("user_id", None)
                out.append(rec)
                if len(out) >= limit:
                    break
    except OSError:
        pass
    return out
