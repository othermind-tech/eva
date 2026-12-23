# core/storage/usage.py
"""
H-01c: where the disk space goes.

A read-only report of what EVA keeps on disk, split into sectors by kind, for one project and for the whole account. It
measures; it never deletes. The sectors are the real stores:

  workspace      the project's files (the agent's output, or the user's own folder for an external project)
  notes          the project's `.eva` notes (tasks, knowledge, errors, policies)
  uploads        files uploaded to the project's library
  knowledge      documents indexed for search
  scratch        the conversations' scratch folders (what a run wrote while working)
  records        the conversations themselves (the append-only record and its blobs)
  restore_points before-images that a rewind can put back

A project's files in a folder of the user's own (an external workspace) are shown but are not EVA's storage, so they are
kept out of the totals.

Walking a big tree is blocking disk work, so the caller runs these functions in a worker thread (Q-10). The walk is bounded
by a shared budget (entries, seconds, and a stop flag for a cancelled request); a sector that ran out of budget is marked
``truncated`` and its number is a lower bound. Links are never followed.
"""

from __future__ import annotations

import os
import pathlib
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Tuple

TOP_ITEMS = 10


@dataclass
class Budget:
    max_entries: int
    max_seconds: float
    stop: threading.Event = field(default_factory=threading.Event)
    entries: int = 0
    truncated: bool = False
    _deadline: float = 0.0

    def __post_init__(self):
        self._deadline = time.monotonic() + self.max_seconds

    def spend(self) -> bool:
        """Count one entry; False when the walk must stop (out of entries or time, or cancelled)."""
        self.entries += 1
        if self.stop.is_set() or self.entries > self.max_entries or (self.entries % 256 == 0 and time.monotonic() > self._deadline):
            self.truncated = True
            return False
        return True


@dataclass
class Measure:
    bytes: int = 0
    files: int = 0
    newest: float = 0.0
    truncated: bool = False

    def add(self, other: "Measure") -> None:
        self.bytes += other.bytes
        self.files += other.files
        self.newest = max(self.newest, other.newest)
        self.truncated = self.truncated or other.truncated


_REPARSE_POINT = 0x400          # Windows: a symbolic link or a junction (Python 3.11 reports a junction as a plain folder)


def _is_link(entry) -> bool:
    if entry.is_symlink():
        return True
    try:
        return bool(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & _REPARSE_POINT)
    except OSError:
        return False


def measure_tree(path, budget: Budget, exclude_top: Iterable[str] = ()) -> Measure:
    """Bytes and files under ``path`` (0 if it is missing). Names in ``exclude_top`` are skipped at the top level only."""
    out = Measure()
    root = pathlib.Path(path)
    skip = set(exclude_top)
    stack: List[Tuple[str, bool]] = [(str(root), True)]
    while stack:
        current, top = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if top and entry.name in skip:
                        continue
                    if not budget.spend():
                        out.truncated = True
                        return out
                    try:
                        if _is_link(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append((entry.path, False))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            out.bytes += st.st_size
                            out.files += 1
                            out.newest = max(out.newest, st.st_mtime)
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def _iso(ts: float) -> Optional[str]:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None


def sector(key: str, label: str, m: Measure, *, items: Optional[List[dict]] = None, note: Optional[str] = None,
           external: bool = False, count: Optional[int] = None) -> dict:
    return {"key": key, "label": label, "bytes": m.bytes, "files": m.files, "items": count if count is not None else (len(items) if items is not None else None),
            "last_modified": _iso(m.newest), "truncated": m.truncated, "external": external, "note": note,
            "top": sorted(items or [], key=lambda i: i["bytes"], reverse=True)[:TOP_ITEMS]}


def _children(path: pathlib.Path) -> List[pathlib.Path]:
    try:
        return sorted(p for p in path.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return []


def per_conversation(folder: pathlib.Path, budget: Budget, exclude_top: Iterable[str] = ()) -> Tuple[Measure, List[dict]]:
    """Measure each subfolder (a conversation) of ``folder``: the total and one item per conversation."""
    total, items = Measure(), []
    for child in _children(folder):
        if budget.stop.is_set():
            total.truncated = True
            break
        m = measure_tree(child, budget, exclude_top)
        total.add(m)
        items.append({"id": child.name, "bytes": m.bytes, "files": m.files, "last_modified": _iso(m.newest)})
    return total, items


def _workspace_root() -> pathlib.Path:
    from config.settings import WORKSPACE_ROOT  # noqa: PLC0415
    return pathlib.Path(WORKSPACE_ROOT)


def _records_root(user_id: str) -> pathlib.Path:
    from core.record import layout  # noqa: PLC0415
    return layout._user_root(user_id)


def _record_sectors(folder: pathlib.Path, budget: Budget) -> Tuple[dict, dict]:
    """The records and the restore points under a folder of conversation record folders."""
    rec_total, rec_items = per_conversation(folder, budget, exclude_top=("restore",))
    rp_total, rp_items = Measure(), []
    for child in _children(folder):
        if budget.stop.is_set():
            rp_total.truncated = True
            break
        m = measure_tree(child / "restore", budget)
        rp_total.add(m)
        if m.bytes:
            rp_items.append({"id": child.name, "bytes": m.bytes, "files": m.files, "last_modified": _iso(m.newest)})
    return (sector("records", "Conversations", rec_total, items=rec_items,
                   note="The conversations themselves. Deleting a conversation removes its record."),
            sector("restore_points", "Restore points", rp_total, items=rp_items,
                   note="Before-images that let a rewind put files back. Purged with the rewound turns after the retention window."))


def _scratch_space(folder: pathlib.Path, budget: Budget) -> dict:
    """P-27: the scratch of the project's chats, helpers and daemon runs (``.eva/scratch``), apart from the project's notes."""
    return sector("scratch_space", "Scratch space", measure_tree(folder / ".eva" / "scratch", budget),
                  note="Throwaway material runs keep while they work (downloads, raw data, experiments). A run clears its own; what is "
                       "left goes a few days after the chat's last message, and a daemon run's when the run ends. (Not the same as Working "
                       "files, which hold what chats made.)")


def project_sectors(user_id: str, project_id: str, workspace_path: Optional[str], external: bool, budget: Budget) -> List[dict]:
    managed = _workspace_root() / str(user_id) / "projects" / str(project_id)
    out: List[dict] = []
    if external and workspace_path:
        out.append(sector("workspace", "Project files", measure_tree(workspace_path, budget, exclude_top=(".eva",)), external=True,
                          note="Your own folder, outside EVA's storage; not counted in the total."))
        out.append(sector("notes", "Project notes", measure_tree(pathlib.Path(workspace_path) / ".eva", budget, exclude_top=("scratch",))))
        out.append(_scratch_space(pathlib.Path(workspace_path), budget))
    else:
        out.append(sector("workspace", "Project files", measure_tree(managed, budget, exclude_top=("files", "knowledge", "conversations", ".eva")),
                          note="What runs wrote into the project."))
        out.append(sector("notes", "Project notes", measure_tree(managed / ".eva", budget, exclude_top=("scratch",))))
        out.append(_scratch_space(managed, budget))
    out.append(sector("uploads", "Uploaded files", measure_tree(managed / "files", budget), note="The project's file library."))
    out.append(sector("knowledge", "Knowledge documents", measure_tree(managed / "knowledge", budget)))
    scratch_total, scratch_items = per_conversation(managed / "conversations", budget)
    out.append(sector("scratch", "Working files", scratch_total, items=scratch_items,
                      note="What each chat's runs wrote into its working folder, results included. In a project these are kept until you "
                           "clear them or delete the chat. (Not the same as Scratch space, which runs clear themselves.)"))
    records, restore = _record_sectors(_records_root(user_id) / "projects" / _safe(project_id) / "conversations", budget)
    out.extend([records, restore])
    return out


def _safe(value: str) -> str:
    from core.record import layout  # noqa: PLC0415
    return layout.safe_name(value)


def account_sectors(user_id: str, budget: Budget) -> List[dict]:
    """The sectors outside any project."""
    root = _workspace_root() / str(user_id)
    out: List[dict] = []
    out.append(sector("uploads", "File library", measure_tree(root / "files", budget), note="Files uploaded to the library (not in a project)."))
    out.append(sector("sandbox", "Workspace sandbox", measure_tree(root / "workspace", budget)))
    scratch_total, scratch_items = per_conversation(root / "conversations", budget)
    out.append(sector("scratch", "Working files", scratch_total, items=scratch_items))
    other = Measure()
    for name in ("skills", "hooks", "memory", "rag"):
        other.add(measure_tree(root / name, budget))
    out.append(sector("settings_data", "Skills, hooks, memory and documents", other))
    user_records = _records_root(user_id)
    records, restore = _record_sectors(user_records / "conversations", budget)
    out.extend([records, restore])
    out.append(sector("daemon_runs", "Daemon runs", measure_tree(user_records / "daemons", budget),
                      note="The newest runs of each daemon are kept; the rest are removed daily."))
    return out


def app_sizes() -> Dict[str, Optional[int]]:
    """Files shared by every user: the database and the logs. Informational; not part of a user's total."""
    from config.settings import DATABASE_URL, LOG_DIR  # noqa: PLC0415
    from core.record.legacy_startup import sqlite_path  # noqa: PLC0415
    db_bytes = None
    db_path = sqlite_path(DATABASE_URL)
    if db_path and os.path.exists(db_path):
        db_bytes = os.path.getsize(db_path)
        for suffix in ("-wal", "-shm"):
            if os.path.exists(db_path + suffix):
                db_bytes += os.path.getsize(db_path + suffix)
    logs = measure_tree(LOG_DIR, Budget(max_entries=20000, max_seconds=3)) if LOG_DIR and os.path.isdir(LOG_DIR) else None
    return {"database_bytes": db_bytes, "logs_bytes": logs.bytes if logs else None}


def total_of(sectors: List[dict]) -> int:
    """EVA's own storage: every sector except the ones in the user's own folders."""
    return sum(s["bytes"] for s in sectors if not s.get("external"))
