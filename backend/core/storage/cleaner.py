# core/storage/cleaner.py
"""
P-21: the manual cleaner: the analysis. It never deletes, moves or writes anything (core/storage/cleaner_run.py does the work).

A cleaner tool analyzes first and lists what it found, with a size, an age and a plain label; the user ticks what to remove and
nothing is touched before that. Every row is one KIND of thing; a row can be opened to see its items and a run can take the whole
row or only some of its items.

Categories and kinds:

  orphans        things nothing in EVA refers to any more (all ticked by default when safe)
    conversation_leftovers  the scratch folder, the record or the restore points of a chat that no longer exists
    daemon_leftovers        the run records of a daemon that no longer exists
    library_leftovers       a file in the user's file library that no entry lists any more
    library_missing         a library entry whose file is gone (review: nothing can open it, but the entry may still matter)
    index_leftovers         search-index entries of a document that was removed
    project_leftovers       the folder of a project that is not in the database (review: it may hold the user's own files)
    user_leftovers          folders of an account that is not in this EVA's database (check first: may be another install's data)
    temp_leftovers          temporary and backup files EVA itself leaves (interrupted conversions, database backups)
  conversations  chats the user may want gone (listed, never ticked): empty_conversations, failed_conversations, idle_conversations
  scratch        scratch_files: what runs wrote into old chats' working folders (check first)
  restore_points restore_points: the before-images of old chats that let a rewind put files back (check first)
  database       database_space: free space inside the database file, given back by compacting it

Rules that keep it safe:
  * Only names EVA itself makes are considered (an id is a UUID); a folder with any other name is never listed.
  * Anything changed in the last hour (``CLEANUP_MIN_AGE_MINUTES``) is skipped: a folder can exist for a moment before the row
    that owns it is committed. A chat with a run in progress is never offered.
  * A chat that EVA's memory refers to is never offered (its record is where a remembered fact came from).
  * Links are never followed; the walk is bounded by the same budget as the storage report (Q-10).
  * What a row would do is decided per item: ``trash`` (recoverable for a while) or ``delete`` (gone at once) for what rebuilds
    itself and for anything over ``CLEANUP_TRASH_MAX_ITEM_MB``; the compacting of the database is its own action.

Rows carry no paths: ``id`` is the kind and an item's id is a hash. The run works the selection out again from the disk.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import pathlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from core.storage import usage

logger = logging.getLogger(__name__)

SAFE, CHECK_FIRST, REVIEW = "safe", "check_first", "review"
TRASH, DELETE, MIXED, COMPACT = "trash", "delete", "mixed", "compact"

CONVERSATION_LEFTOVERS = "conversation_leftovers"
DAEMON_LEFTOVERS = "daemon_leftovers"
LIBRARY_LEFTOVERS = "library_leftovers"
LIBRARY_MISSING = "library_missing"
INDEX_LEFTOVERS = "index_leftovers"
PROJECT_LEFTOVERS = "project_leftovers"
USER_LEFTOVERS = "user_leftovers"
TEMP_LEFTOVERS = "temp_leftovers"
EMPTY_CONVERSATIONS = "empty_conversations"
FAILED_CONVERSATIONS = "failed_conversations"
IDLE_CONVERSATIONS = "idle_conversations"
SCRATCH_FILES = "scratch_files"
RESTORE_POINTS = "restore_points"
DATABASE_SPACE = "database_space"

CATEGORY_ORPHANS, CATEGORY_CONVERSATIONS, CATEGORY_SCRATCH, CATEGORY_RESTORE, CATEGORY_DATABASE = (
    "orphans", "conversations", "scratch", "restore_points", "database")
CATEGORIES = (CATEGORY_ORPHANS, CATEGORY_CONVERSATIONS, CATEGORY_SCRATCH, CATEGORY_RESTORE, CATEGORY_DATABASE)

KINDS_BY_CATEGORY: Dict[str, Tuple[str, ...]] = {
    CATEGORY_ORPHANS: (CONVERSATION_LEFTOVERS, DAEMON_LEFTOVERS, LIBRARY_LEFTOVERS, LIBRARY_MISSING, INDEX_LEFTOVERS,
                       PROJECT_LEFTOVERS, USER_LEFTOVERS, TEMP_LEFTOVERS),
    CATEGORY_CONVERSATIONS: (EMPTY_CONVERSATIONS, FAILED_CONVERSATIONS, IDLE_CONVERSATIONS),
    CATEGORY_SCRATCH: (SCRATCH_FILES,),
    CATEGORY_RESTORE: (RESTORE_POINTS,),
    CATEGORY_DATABASE: (DATABASE_SPACE,),
}
CATEGORY_OF = {k: c for c, ks in KINDS_BY_CATEGORY.items() for k in ks}
ORPHAN_KINDS = KINDS_BY_CATEGORY[CATEGORY_ORPHANS]
FILE_ORPHAN_KINDS = (CONVERSATION_LEFTOVERS, DAEMON_LEFTOVERS, LIBRARY_LEFTOVERS, USER_LEFTOVERS, TEMP_LEFTOVERS)
CONVERSATION_KINDS = KINDS_BY_CATEGORY[CATEGORY_CONVERSATIONS]
ALL_KINDS = tuple(k for ks in KINDS_BY_CATEGORY.values() for k in ks)

# deleted outright, never trashed: what rebuilds itself or is only an index or a count of something else
OUTRIGHT_KINDS = {TEMP_LEFTOVERS, INDEX_LEFTOVERS, LIBRARY_MISSING, SCRATCH_FILES, RESTORE_POINTS, DATABASE_SPACE}
REBUILDS_ITSELF = OUTRIGHT_KINDS
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_MB = 1024 * 1024
_MAX_PREVIEW_ITEMS = 200


@dataclass
class Roots:
    """Where EVA keeps things. Built from the settings; a test builds its own."""
    workspace: pathlib.Path          # ~/eva_workspace
    transcripts: pathlib.Path        # the record store
    database_dir: Optional[pathlib.Path] = None     # the folder of the database file, for its backups
    database_file: Optional[pathlib.Path] = None    # the database file (SQLite only), for compacting

    @classmethod
    def from_settings(cls) -> "Roots":
        from config.settings import DATABASE_URL, TRANSCRIPTS_DIR, WORKSPACE_ROOT  # noqa: PLC0415
        db_dir = db_file = None
        if DATABASE_URL.startswith("sqlite"):
            raw = DATABASE_URL.split("///", 1)[-1]
            if raw and raw != ":memory:":
                db_file = pathlib.Path(raw).resolve()
                db_dir = db_file.parent
        return cls(pathlib.Path(WORKSPACE_ROOT), pathlib.Path(TRANSCRIPTS_DIR), db_dir, db_file)


@dataclass
class ConvInfo:
    id: str
    title: Optional[str]
    project_id: Optional[str]
    created: float
    updated: float


@dataclass
class AttInfo:
    id: str
    filename: Optional[str]
    blob_path: Optional[str]
    project_id: Optional[str]
    created: float
    links: int


@dataclass
class VecGroup:
    project_id: Optional[str]
    filename: str
    chunks: int
    bytes: int


@dataclass
class Known:
    """What the database (and the search index) says exists, for the user being scanned (and every user's id)."""
    user_id: str
    conversation_ids: Set[str] = field(default_factory=set)
    daemon_ids: Set[str] = field(default_factory=set)
    blob_names: Dict[Optional[str], Set[str]] = field(default_factory=dict)       # project id (None = global library) -> file names
    all_user_ids: Set[str] = field(default_factory=set)
    conversations: List[ConvInfo] = field(default_factory=list)
    memory_refs: Set[str] = field(default_factory=set)                            # chats a memory entry points to
    run_statuses: Dict[str, List[str]] = field(default_factory=dict)              # chat id -> the status of each of its runs
    newest_run: Dict[str, float] = field(default_factory=dict)
    busy_ids: Set[str] = field(default_factory=set)                               # chats with a run in progress
    project_ids: Set[str] = field(default_factory=set)
    used_project_ids: Set[str] = field(default_factory=set)                       # named by a chat, a daemon or a library entry
    attachments: List[AttInfo] = field(default_factory=list)
    vector_groups: List[VecGroup] = field(default_factory=list)
    db_reclaim_bytes: Optional[int] = None
    cache: Dict[str, Any] = field(default_factory=dict)                           # per scan, so a measurement is made once


@dataclass
class Item:
    path: Optional[pathlib.Path] = None      # never sent to the client
    bytes: int = 0
    files: int = 0
    newest: float = 0.0
    label: str = ""                          # plain title of the item, for the item list
    ref: Optional[Dict[str, Any]] = None     # what a run needs for an item that is not a path (never sent)
    detail: str = ""

    @property
    def id(self) -> str:
        basis = str(self.path) if self.path is not None else json.dumps(self.ref or {}, sort_keys=True, default=str)
        return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]


@dataclass
class Finding:
    kind: str
    category: str
    title: str
    detail: str
    safety: str
    items: List[Item] = field(default_factory=list)
    truncated: bool = False
    action_override: Optional[str] = None    # COMPACT for the database

    @property
    def id(self) -> str:
        return self.kind

    @property
    def bytes(self) -> int:
        return sum(i.bytes for i in self.items)

    @property
    def files(self) -> int:
        return sum(i.files for i in self.items)

    @property
    def newest(self) -> float:
        return max((i.newest for i in self.items), default=0.0)

    @property
    def ticked_by_default(self) -> bool:
        """Only a safe orphan is ticked for the user. Everything optional, and anything that needs a look, is left for them."""
        return self.safety == SAFE and self.category == CATEGORY_ORPHANS


def item_action(kind: str, item_bytes: int, max_item_mb: Optional[int] = None) -> str:
    """What one item would do: ``delete`` for what rebuilds itself and for anything large, otherwise ``trash``."""
    if max_item_mb is None:
        from config.settings import CLEANUP_TRASH_MAX_ITEM_MB as max_item_mb  # noqa: PLC0415
    if kind == DATABASE_SPACE:
        return COMPACT
    if kind in OUTRIGHT_KINDS:
        return DELETE
    return DELETE if item_bytes > int(max_item_mb) * _MB else TRASH


def row_action(finding: Finding, max_item_mb: Optional[int] = None) -> Tuple[str, int, int]:
    """(``trash`` | ``delete`` | ``mixed`` | ``compact``, bytes that would go to the trash, bytes deleted at once) for one finding."""
    if finding.action_override:
        return finding.action_override, 0, 0 if finding.action_override == COMPACT else finding.bytes
    trash_b = delete_b = 0
    for item in finding.items:
        if item_action(finding.kind, item.bytes, max_item_mb) == TRASH:
            trash_b += item.bytes
        else:
            delete_b += item.bytes
    if trash_b and delete_b:
        return MIXED, trash_b, delete_b
    return (TRASH if trash_b else DELETE), trash_b, delete_b


# ---------------------------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------------------------

def _is_uuid(name: str) -> bool:
    return bool(_UUID.match(name or ""))


class _Entry:
    """Just enough of os.DirEntry for usage._is_link."""
    def __init__(self, path: pathlib.Path):
        self._p = path

    def is_symlink(self) -> bool:
        return self._p.is_symlink()

    def stat(self, follow_symlinks: bool = True):
        return os.stat(self._p, follow_symlinks=follow_symlinks)


def _dirs(path: pathlib.Path) -> List[pathlib.Path]:
    try:
        return sorted(p for p in path.iterdir() if p.is_dir() and not p.is_symlink() and not usage._is_link(_Entry(p)))
    except OSError:
        return []


def _measure_dir(path: pathlib.Path, budget: usage.Budget, label: str = "", exclude_top: Iterable[str] = ()) -> Item:
    m = usage.measure_tree(path, budget, exclude_top)
    newest = m.newest
    if not newest:
        try:
            newest = path.stat().st_mtime                 # an empty folder: its own time
        except OSError:
            newest = 0.0
    return Item(path, m.bytes, m.files, newest, label)


def _measure_file(path: pathlib.Path, label: str = "") -> Optional[Item]:
    try:
        st = path.stat()
    except OSError:
        return None
    return Item(path, st.st_size, 1, st.st_mtime, label)


def _old_enough(item: Item, now: float, min_age_s: float) -> bool:
    return (now - item.newest) >= min_age_s


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y").lstrip("0") if ts else "unknown date"


def _plural(n: int, word: str, plural: Optional[str] = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


# ---------------------------------------------------------------------------------------------------------------------
# the scanners (blocking disk work: the caller runs them in a worker thread)
# ---------------------------------------------------------------------------------------------------------------------

def _conversation_folders(base: pathlib.Path) -> Iterable[pathlib.Path]:
    """The conversation folders under one user root: flat, and inside each project."""
    yield from _dirs(base / "conversations")
    for project in _dirs(base / "projects"):
        yield from _dirs(project / "conversations")


def scan_conversation_leftovers(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    ids: Set[str] = set()
    for base in (roots.workspace / known.user_id, roots.transcripts / known.user_id):
        for folder in _conversation_folders(base):
            if not _is_uuid(folder.name) or folder.name in known.conversation_ids:
                continue
            if folder.name in known.daemon_ids:
                continue          # older runs of a daemon that still exists wrote their subagent lanes here (fixed 2026-12-02): not a deleted chat
            item = _measure_dir(folder, budget, "Leftover of a deleted chat")
            if _old_enough(item, now, min_age_s):
                item.detail = f"Last changed {_day(item.newest)}"
                items.append(item)
                ids.add(folder.name)
    n = len(ids)
    return Finding(CONVERSATION_LEFTOVERS, CATEGORY_ORPHANS, "Files left behind by deleted chats",
                   f"Working files and history of {_plural(n, 'chat')} that no longer exist. Nothing in EVA refers to them." if n
                   else "No chat leftovers found.", SAFE, items, budget.truncated)


def scan_daemon_leftovers(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    for folder in _dirs(roots.transcripts / known.user_id / "daemons"):
        if _is_uuid(folder.name) and folder.name not in known.daemon_ids:
            item = _measure_dir(folder, budget, "Run history of a deleted daemon")
            if _old_enough(item, now, min_age_s):
                item.detail = f"Last changed {_day(item.newest)}"
                items.append(item)
    n = len(items)
    return Finding(DAEMON_LEFTOVERS, CATEGORY_ORPHANS, "Run history of deleted daemons",
                   f"The record of the past runs of {_plural(n, 'daemon')} that no longer exist." if n else "No daemon leftovers found.",
                   SAFE, items, budget.truncated)


def _library_places(roots: Roots, user_id: str) -> List[Tuple[Optional[str], pathlib.Path]]:
    user_root = roots.workspace / user_id
    places: List[Tuple[Optional[str], pathlib.Path]] = [(None, user_root / "files")]
    for project in _dirs(user_root / "projects"):
        places.append((project.name, project / "files"))
    return places


def scan_library_leftovers(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    for project_id, folder in _library_places(roots, known.user_id):
        listed = known.blob_names.get(project_id, set())
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if not budget.spend():
                break
            if not entry.is_file(follow_symlinks=False) or usage._is_link(entry) or entry.name in listed:
                continue
            item = _measure_file(pathlib.Path(entry.path), entry.name)
            if item and _old_enough(item, now, min_age_s):
                item.detail = f"Added {_day(item.newest)}"
                items.append(item)
    n = len(items)
    return Finding(LIBRARY_LEFTOVERS, CATEGORY_ORPHANS, "Uploaded files that nothing lists any more",
                   f"{_plural(n, 'file')} in your file library with no entry. They cannot be opened from EVA." if n
                   else "No library leftovers found.", SAFE, items, budget.truncated)


def scan_library_missing(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    used = 0
    user_root = roots.workspace / known.user_id
    for att in known.attachments:
        if not att.blob_path or (now - att.created) < min_age_s:
            continue
        base = (user_root / "projects" / att.project_id / "files") if att.project_id else (user_root / "files")
        if (base / att.blob_path).exists():
            continue
        if att.links:
            used += 1                       # a chat still refers to it: left alone, only counted
            continue
        items.append(Item(None, 0, 0, att.created, att.filename or "Unnamed file", {"attachment_id": att.id},
                          f"Added {_day(att.created)}; the file itself is gone"))
    n = len(items)
    tail = f" {_plural(used, 'more entry', 'more entries')} still used by a chat {'is' if used == 1 else 'are'} left alone." if used else ""
    return Finding(LIBRARY_MISSING, CATEGORY_ORPHANS, "Library entries whose file is gone",
                   (f"{_plural(n, 'entry', 'entries')} in your file library whose file no longer exists. Removing the entry cannot bring it back."
                    + tail) if n else "No library entries with a missing file found." + tail, REVIEW, items, False)


def scan_index_leftovers(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    user_root = roots.workspace / known.user_id
    for g in known.vector_groups:
        base = (user_root / "projects" / g.project_id / "knowledge") if g.project_id else (user_root / "rag")
        if (base / g.filename).exists():
            continue
        items.append(Item(None, g.bytes, g.chunks, 0.0, f"Search index of '{g.filename}'", {"project_id": g.project_id, "filename": g.filename},
                          f"{_plural(g.chunks, 'entry', 'entries')} for a document that was removed"))
    n = len(items)
    return Finding(INDEX_LEFTOVERS, CATEGORY_ORPHANS, "Search index of removed documents",
                   f"Search entries for {_plural(n, 'document')} that no longer exist; they can still turn up in searches." if n
                   else "No search index leftovers found.", SAFE, items, False)


def scan_project_leftovers(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    for folder in _dirs(roots.workspace / known.user_id / "projects"):
        if not _is_uuid(folder.name) or folder.name in known.project_ids or folder.name in known.used_project_ids:
            continue
        item = _measure_dir(folder, budget, "Folder of a project that no longer exists")
        if _old_enough(item, now, min_age_s):
            item.detail = f"Last changed {_day(item.newest)}"
            items.append(item)
    n = len(items)
    return Finding(PROJECT_LEFTOVERS, CATEGORY_ORPHANS, "Folders of projects that no longer exist",
                   f"{_plural(n, 'folder')} of projects that are not in EVA any more. They may hold files you made yourself: look before removing."
                   if n else "No project leftovers found.", REVIEW, items, budget.truncated)


def scan_user_leftovers(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    names: Set[str] = set()
    for root in (roots.workspace, roots.transcripts):
        for folder in _dirs(root):
            if not _is_uuid(folder.name) or folder.name in known.all_user_ids:
                continue
            item = _measure_dir(folder, budget, "Data of an account that no longer exists")
            if _old_enough(item, now, min_age_s):
                item.detail = f"Last changed {_day(item.newest)}"
                items.append(item)
                names.add(folder.name)
    n = len(names)
    return Finding(USER_LEFTOVERS, CATEGORY_ORPHANS, "Data of accounts that no longer exist",
                   f"Folders of {_plural(n, 'account')} that are not in this EVA's database. Check they are not data of "
                   "another EVA install that you still want." if n else "No leftover account folders found.", CHECK_FIRST, items, budget.truncated)


def scan_temp_leftovers(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    items: List[Item] = []
    # a conversion of old data that was interrupted leaves a ".converting-*" folder (core/record/legacy_conversion.py)
    for user in _dirs(roots.transcripts):
        for parent in (user / "conversations", *[p / "conversations" for p in _dirs(user / "projects")]):
            for folder in _dirs(parent):
                if folder.name.startswith(".converting-"):
                    item = _measure_dir(folder, budget, "An interrupted conversion")
                    if _old_enough(item, now, min_age_s):
                        item.detail = f"Left on {_day(item.newest)}"
                        items.append(item)
    if roots.database_dir is not None:                    # copies of the database made by hand or by an upgrade
        try:
            for entry in os.scandir(roots.database_dir):
                if entry.is_file(follow_symlinks=False) and re.match(r"^eva\.db\.bak", entry.name):
                    item = _measure_file(pathlib.Path(entry.path), "An old copy of the database")
                    if item and _old_enough(item, now, min_age_s):
                        item.detail = f"Made {_day(item.newest)}"
                        items.append(item)
        except OSError:
            pass
    n = len(items)
    return Finding(TEMP_LEFTOVERS, CATEGORY_ORPHANS, "Temporary and backup files left by EVA",
                   f"{_plural(n, 'item')}: interrupted conversions and old copies of the database. EVA does not use them."
                   if n else "No temporary leftovers found.", SAFE, items, budget.truncated)


# --- chats and their working files -----------------------------------------------------------------------------------

def _chat_places(roots: Roots, user_id: str, conv: ConvInfo) -> Tuple[List[pathlib.Path], List[pathlib.Path]]:
    """(record folders, scratch folders) of a chat that exist on disk: the flat place and the project's."""
    records, scratch = [], []
    for base, out in ((roots.transcripts / user_id, records), (roots.workspace / user_id, scratch)):
        places = [base / "conversations" / conv.id]
        if conv.project_id:
            places.append(base / "projects" / conv.project_id / "conversations" / conv.id)
        for p in places:
            if p.is_dir() and not p.is_symlink():
                out.append(p)
    return records, scratch


def _has_user_message(folders: List[pathlib.Path]) -> bool:
    """True when a record holds at least one message from the user. Reads only the first segments, and only until it finds one."""
    for folder in folders:
        try:
            names = sorted(n for n in os.listdir(folder) if re.match(r"^\d{4,}\.jsonl$", n))
        except OSError:
            continue
        for name in names[:3]:
            try:
                with open(folder / name, "r", encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh):
                        if i > 400:
                            break
                        if '"kind":"user"' in line or '"kind": "user"' in line:
                            return True
            except OSError:
                continue
    return False


def _chat_measures(roots: Roots, known: Known, budget: usage.Budget) -> Dict[str, Dict[str, Any]]:
    """Per chat: its record and scratch folders, their size and newest change. Made once per scan."""
    cached = known.cache.get("chat_measures")
    if cached is not None:
        return cached
    out: Dict[str, Dict[str, Any]] = {}
    for conv in known.conversations:
        if budget.stop.is_set():
            break
        records, scratch = _chat_places(roots, known.user_id, conv)
        total = usage.Measure()
        for p in records:
            total.add(usage.measure_tree(p, budget))
        for p in scratch:
            total.add(usage.measure_tree(p, budget, exclude_top=(".project_link",)))
        out[conv.id] = {"records": records, "scratch": scratch, "bytes": total.bytes, "files": total.files, "newest": total.newest}
    known.cache["chat_measures"] = out
    return out


def _chat_item(conv: ConvInfo, m: Dict[str, Any], detail: str) -> Item:
    newest = max(m["newest"], conv.updated, conv.created)
    return Item(None, m["bytes"], m["files"], newest, conv.title or "Untitled chat",
                {"conversation_id": conv.id, "project_id": conv.project_id}, detail)


def _scan_chats(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float, kind: str) -> Finding:
    from config.settings import CLEANUP_EMPTY_CHAT_DAYS, CLEANUP_FAILED_CHAT_DAYS, CLEANUP_IDLE_CHAT_DAYS  # noqa: PLC0415
    failed_states = {"failed", "cancelled", "aborted", "error", "timeout"}
    measures = _chat_measures(roots, known, budget)
    items: List[Item] = []
    kept_for_memory = 0
    for conv in known.conversations:
        m = measures.get(conv.id)
        if m is None or conv.id in known.busy_ids:
            continue
        last_change = max(m["newest"], conv.updated, conv.created)
        if now - last_change < min_age_s:
            continue
        if conv.id in known.memory_refs:
            kept_for_memory += 1
            continue
        age_days = (now - conv.created) / 86400
        empty = not _has_user_message(m["records"])
        statuses = known.run_statuses.get(conv.id, [])
        failed_only = bool(statuses) and all(s in failed_states for s in statuses)
        newest_run = known.newest_run.get(conv.id, 0.0)
        if kind == EMPTY_CONVERSATIONS and empty and age_days >= CLEANUP_EMPTY_CHAT_DAYS:
            items.append(_chat_item(conv, m, f"Started {_day(conv.created)}, never used"))
        elif kind == FAILED_CONVERSATIONS and not empty and failed_only and (now - newest_run) / 86400 >= CLEANUP_FAILED_CHAT_DAYS:
            items.append(_chat_item(conv, m, f"Started {_day(conv.created)}; every run in it failed"))
        elif kind == IDLE_CONVERSATIONS and not empty and not failed_only and (now - last_change) / 86400 >= CLEANUP_IDLE_CHAT_DAYS:
            items.append(_chat_item(conv, m, f"Started {_day(conv.created)}, last used {_day(last_change)}"))
    n = len(items)
    tail = f" {_plural(kept_for_memory, 'chat')} that EVA's memory refers to {'is' if kept_for_memory == 1 else 'are'} never offered." if kept_for_memory else ""
    titles = {
        EMPTY_CONVERSATIONS: ("Chats that were never used", f"{_plural(n, 'chat')} with no message from you, started at least {CLEANUP_EMPTY_CHAT_DAYS} days ago."),
        FAILED_CONVERSATIONS: ("Chats where every run failed", f"{_plural(n, 'chat')} where nothing ever worked, at least {CLEANUP_FAILED_CHAT_DAYS} days old."),
        IDLE_CONVERSATIONS: ("Chats you have not touched for a long time", f"{_plural(n, 'chat')} untouched for at least {CLEANUP_IDLE_CHAT_DAYS} days."),
    }
    title, detail = titles[kind]
    return Finding(kind, CATEGORY_CONVERSATIONS, title, (detail if n else "Nothing found.") + tail, REVIEW, items, budget.truncated)


def scan_empty_conversations(roots, known, budget, now, min_age_s):
    return _scan_chats(roots, known, budget, now, min_age_s, EMPTY_CONVERSATIONS)


def scan_failed_conversations(roots, known, budget, now, min_age_s):
    return _scan_chats(roots, known, budget, now, min_age_s, FAILED_CONVERSATIONS)


def scan_idle_conversations(roots, known, budget, now, min_age_s):
    return _scan_chats(roots, known, budget, now, min_age_s, IDLE_CONVERSATIONS)


def _scan_chat_files(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float, kind: str) -> Finding:
    from config.settings import CLEANUP_SCRATCH_DAYS  # noqa: PLC0415
    items: List[Item] = []
    for conv in known.conversations:
        if budget.stop.is_set():
            break
        if conv.id in known.busy_ids:
            continue
        records, scratch = _chat_places(roots, known.user_id, conv)
        if kind == SCRATCH_FILES:
            dirs, exclude = scratch, (".project_link",)
        else:
            dirs, exclude = [r / "restore" for r in records if (r / "restore").is_dir()], ()
        if not dirs:
            continue
        total = usage.Measure()
        for d in dirs:
            total.add(usage.measure_tree(d, budget, exclude_top=exclude))
        if not total.files:
            continue
        newest = max(total.newest, conv.updated)
        if (now - newest) < max(CLEANUP_SCRATCH_DAYS * 86400, min_age_s):
            continue
        what = "working files" if kind == SCRATCH_FILES else "restore points"
        items.append(Item(None, total.bytes, total.files, newest, conv.title or "Untitled chat",
                          {"conversation_id": conv.id, "project_id": conv.project_id, "dirs": [str(d) for d in dirs]},
                          f"{what.capitalize()} not touched since {_day(newest)}"))
    n = len(items)
    if kind == SCRATCH_FILES:
        return Finding(kind, CATEGORY_SCRATCH, "Working files of old chats",
                       f"What runs wrote while working in {_plural(n, 'chat')} untouched for {CLEANUP_SCRATCH_DAYS} days or more. "
                       "Check you do not need any of it: it is your agent's output." if n else "No old working files found.",
                       CHECK_FIRST, items, budget.truncated)
    return Finding(kind, CATEGORY_RESTORE, "Restore points of old chats",
                   f"The saved states that let you rewind {_plural(n, 'chat')} untouched for {CLEANUP_SCRATCH_DAYS} days or more. "
                   "Without them those chats can no longer put files back." if n else "No old restore points found.",
                   CHECK_FIRST, items, budget.truncated)


def scan_scratch_files(roots, known, budget, now, min_age_s):
    return _scan_chat_files(roots, known, budget, now, min_age_s, SCRATCH_FILES)


def scan_restore_points(roots, known, budget, now, min_age_s):
    return _scan_chat_files(roots, known, budget, now, min_age_s, RESTORE_POINTS)


def scan_database_space(roots: Roots, known: Known, budget: usage.Budget, now: float, min_age_s: float) -> Finding:
    from config.settings import CLEANUP_DB_MIN_RECLAIM_MB  # noqa: PLC0415
    reclaim = known.db_reclaim_bytes
    items: List[Item] = []
    if reclaim is not None and reclaim >= CLEANUP_DB_MIN_RECLAIM_MB * _MB:
        items.append(Item(None, reclaim, 0, 0.0, "EVA's database", {"compact": True}, "Free space left inside the database file"))
    return Finding(DATABASE_SPACE, CATEGORY_DATABASE, "Free space inside EVA's database",
                   "Deleting things leaves empty space inside the database file, and the file does not shrink by itself. Compacting gives "
                   "that space back to the disk. It takes a moment and needs EVA to be idle." if items else "The database has no free space worth giving back.",
                   SAFE, items, False, action_override=COMPACT)


_SCANNERS = {
    CONVERSATION_LEFTOVERS: scan_conversation_leftovers,
    DAEMON_LEFTOVERS: scan_daemon_leftovers,
    LIBRARY_LEFTOVERS: scan_library_leftovers,
    LIBRARY_MISSING: scan_library_missing,
    INDEX_LEFTOVERS: scan_index_leftovers,
    PROJECT_LEFTOVERS: scan_project_leftovers,
    USER_LEFTOVERS: scan_user_leftovers,
    TEMP_LEFTOVERS: scan_temp_leftovers,
    EMPTY_CONVERSATIONS: scan_empty_conversations,
    FAILED_CONVERSATIONS: scan_failed_conversations,
    IDLE_CONVERSATIONS: scan_idle_conversations,
    SCRATCH_FILES: scan_scratch_files,
    RESTORE_POINTS: scan_restore_points,
    DATABASE_SPACE: scan_database_space,
}


# ---------------------------------------------------------------------------------------------------------------------
# what the database and the search index say exists
# ---------------------------------------------------------------------------------------------------------------------

def _ts(value) -> float:
    if value is None:
        return 0.0
    try:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    except AttributeError:
        return 0.0


def load_vector_groups(user_id: str) -> List[VecGroup]:
    """The user's search-index entries grouped by document (blocking). Empty when the index cannot be read."""
    try:
        from config.settings import settings  # noqa: PLC0415
        from core.rag.client import get_chroma_client  # noqa: PLC0415
        coll = get_chroma_client().get_or_create_collection(name=settings.chroma.CHROMA_COLLECTION, metadata={"hnsw:space": "cosine"})
        groups: Dict[Tuple[Optional[str], str], List[int]] = {}
        offset, page = 0, 1000
        while True:
            res = coll.get(where={"tenant_id": {"$eq": str(user_id)}}, include=["metadatas"], limit=page, offset=offset)
            metas = res.get("metadatas") or []
            for m in metas:
                m = m or {}
                name = m.get("source_filename")
                if not name:
                    continue
                g = groups.setdefault((m.get("project_id") or None, str(name)), [0, 0])
                g[0] += 1
                g[1] += len(str(m.get("text") or "").encode("utf-8"))
            if len(metas) < page:
                break
            offset += page
        return [VecGroup(p, f, c, b) for (p, f), (c, b) in groups.items()]
    except Exception:  # noqa: BLE001 -- no index to check is not a failure of the scan
        logger.info("Cleanup scan: the search index could not be read; its leftovers are not checked", exc_info=True)
        return []


def delete_vector_group(user_id: str, project_id: Optional[str], filename: str) -> int:
    """Remove the index entries of one document of this user (blocking). Returns how many went."""
    from config.settings import settings  # noqa: PLC0415
    from core.rag.client import get_chroma_client  # noqa: PLC0415
    coll = get_chroma_client().get_or_create_collection(name=settings.chroma.CHROMA_COLLECTION, metadata={"hnsw:space": "cosine"})
    ids: List[str] = []
    offset, page = 0, 1000
    while True:
        res = coll.get(where={"$and": [{"tenant_id": {"$eq": str(user_id)}}, {"source_filename": {"$eq": filename}}]},
                       include=["metadatas"], limit=page, offset=offset)
        got = res.get("ids") or []
        metas = res.get("metadatas") or []
        for i, m in zip(got, metas):
            if ((m or {}).get("project_id") or None) == (project_id or None):
                ids.append(i)
        if len(got) < page:
            break
        offset += page
    for start in range(0, len(ids), 500):
        coll.delete(ids=ids[start:start + 500])
    return len(ids)


def database_reclaim_bytes(roots: Roots) -> Optional[int]:
    """The free space inside the SQLite file (pages on its free list), or None when it is not a SQLite file we can open."""
    if roots.database_file is None or not roots.database_file.is_file():
        return None
    import sqlite3  # noqa: PLC0415
    try:
        uri = "file:" + str(roots.database_file).replace("\\", "/") + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            free = con.execute("PRAGMA freelist_count").fetchone()[0]
            size = con.execute("PRAGMA page_size").fetchone()[0]
        finally:
            con.close()
        return int(free) * int(size)
    except sqlite3.Error:
        return None


def is_busy(conversation_id: str) -> bool:
    """A run is in progress in this chat."""
    try:
        from core.execution import execution_registry  # noqa: PLC0415
        from core.execution.models import ExecutionStatus  # noqa: PLC0415
        busy = {ExecutionStatus.RUNNING, ExecutionStatus.PENDING, ExecutionStatus.AWAITING_APPROVAL, ExecutionStatus.PLANNING,
                ExecutionStatus.VERIFYING, ExecutionStatus.AWAITING_PLAN_APPROVAL, ExecutionStatus.AWAITING_STEP_EXTENSION,
                ExecutionStatus.AWAITING_INPUT}
        latest = execution_registry.get_latest(conversation_id)
        return latest is not None and latest.status in busy
    except Exception:  # noqa: BLE001
        return False


async def load_known(user_id: str, roots: Optional[Roots] = None, kinds: Optional[Iterable[str]] = None) -> Known:
    """What the database says exists (async: it reads the database). ``kinds`` limits what is loaded to what those kinds need."""
    from sqlalchemy import func, select  # noqa: PLC0415
    from core.db.models import (Attachment, AgentMemoryEntry, Conversation, ConversationAttachment, DaemonConfig,  # noqa: PLC0415
                                ExecutionMetrics, Project, User, UserMemoryFact)
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    wanted = set(kinds) if kinds is not None else set(ALL_KINDS)
    need_chats = bool(wanted & (set(CONVERSATION_KINDS) | {SCRATCH_FILES, RESTORE_POINTS}))
    known = Known(user_id=str(user_id))
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(Conversation.id, Conversation.title, Conversation.project_id, Conversation.created_at,
                                        Conversation.updated_at).where(Conversation.user_id == user_id))).all()
        known.conversation_ids = {str(r[0]) for r in rows}
        known.daemon_ids = {str(r[0]) for r in (await db.execute(select(DaemonConfig.id).where(DaemonConfig.user_id == user_id))).all()}
        known.all_user_ids = {str(r[0]) for r in (await db.execute(select(User.id))).all()}
        known.project_ids = {str(r[0]) for r in (await db.execute(select(Project.id).where(Project.user_id == user_id))).all()}
        known.used_project_ids = {str(r[2]) for r in rows if r[2]}
        known.used_project_ids |= {str(r[0]) for r in (await db.execute(
            select(DaemonConfig.project_id).where(DaemonConfig.user_id == user_id, DaemonConfig.project_id.isnot(None)))).all()}
        att_rows = (await db.execute(select(Attachment.id, Attachment.filename, Attachment.blob_path, Attachment.project_id,
                                            Attachment.created_at).where(Attachment.user_id == user_id))).all()
        links = dict((await db.execute(select(ConversationAttachment.attachment_id, func.count()).where(
            ConversationAttachment.attachment_id.in_([a[0] for a in att_rows])).group_by(ConversationAttachment.attachment_id))).all()) if att_rows else {}
        for aid, fname, blob, pid, created in att_rows:
            if blob:
                known.blob_names.setdefault(pid, set()).add(str(blob))
            if pid:
                known.used_project_ids.add(str(pid))
            known.attachments.append(AttInfo(str(aid), fname, blob, pid, _ts(created), int(links.get(aid, 0))))
        if need_chats:
            known.conversations = [ConvInfo(str(r[0]), r[1], r[2], _ts(r[3]), _ts(r[4])) for r in rows]
            refs = set()
            for model in (UserMemoryFact, AgentMemoryEntry):
                refs |= {str(r[0]) for r in (await db.execute(select(model.source_conversation_id).where(
                    model.user_id == user_id, model.source_conversation_id.isnot(None)))).all()}
            known.memory_refs = refs
            for cid, status, created in (await db.execute(select(ExecutionMetrics.conversation_id, ExecutionMetrics.status,
                                                                ExecutionMetrics.created_at).where(
                    ExecutionMetrics.user_id == user_id, ExecutionMetrics.conversation_id.isnot(None)))).all():
                known.run_statuses.setdefault(str(cid), []).append(str(status or "").lower())
                known.newest_run[str(cid)] = max(known.newest_run.get(str(cid), 0.0), _ts(created))
            known.busy_ids = {c.id for c in known.conversations if is_busy(c.id)}
    if INDEX_LEFTOVERS in wanted:
        known.vector_groups = await asyncio.to_thread(load_vector_groups, str(user_id))
    if DATABASE_SPACE in wanted and roots is not None:
        known.db_reclaim_bytes = await asyncio.to_thread(database_reclaim_bytes, roots)
    return known


# ---------------------------------------------------------------------------------------------------------------------
# the scan
# ---------------------------------------------------------------------------------------------------------------------

def scan_blocking(roots: Roots, known: Known, kinds: Iterable[str], budget: usage.Budget, now: Optional[float] = None,
                  min_age_minutes: Optional[int] = None) -> List[Finding]:
    """Run the scanners for ``kinds`` (blocking disk work)."""
    if min_age_minutes is None:
        from config.settings import CLEANUP_MIN_AGE_MINUTES as min_age_minutes  # noqa: PLC0415
    now = time.time() if now is None else now
    out: List[Finding] = []
    for kind in kinds:
        scanner = _SCANNERS.get(kind)
        if scanner is None:
            continue
        try:
            out.append(scanner(roots, known, budget, now, int(min_age_minutes) * 60))
        except Exception:  # noqa: BLE001 -- one scanner failing must not hide the others
            logger.warning("Cleanup scan: %s could not be scanned", kind, exc_info=True)
    return out


def kinds_for(categories: Optional[Iterable[str]] = None, kinds: Optional[Iterable[str]] = None) -> Tuple[str, ...]:
    """The kinds a scan covers: the named kinds, else the kinds of the named categories, else everything."""
    if kinds is not None:
        wanted = set(kinds)
        return tuple(k for k in ALL_KINDS if k in wanted)
    cats = set(categories) if categories else set(CATEGORIES)
    return tuple(k for c in CATEGORIES if c in cats for k in KINDS_BY_CATEGORY[c])


async def scan(user_id: str, categories: Optional[Iterable[str]] = None, roots: Optional[Roots] = None,
               budget: Optional[usage.Budget] = None, now: Optional[float] = None, min_age_minutes: Optional[int] = None,
               kinds: Optional[Iterable[str]] = None, known: Optional[Known] = None) -> Tuple[List[Finding], bool]:
    """(findings, truncated). Read-only. No ``categories`` means every category there is."""
    todo = kinds_for(categories, kinds)
    if budget is None:
        from config.settings import STORAGE_REPORT_MAX_ENTRIES, STORAGE_REPORT_MAX_SECONDS  # noqa: PLC0415
        budget = usage.Budget(STORAGE_REPORT_MAX_ENTRIES, STORAGE_REPORT_MAX_SECONDS)
    roots = roots or Roots.from_settings()
    known = known or await load_known(user_id, roots, todo)
    try:
        findings = await asyncio.to_thread(scan_blocking, roots, known, todo, budget, now, min_age_minutes)
    except asyncio.CancelledError:
        budget.stop.set()                # a thread cannot be killed: tell the walk to stop
        raise
    return findings, budget.truncated


def preview_items(finding: Finding) -> Tuple[List[Dict[str, Any]], bool]:
    """The items of a row for a client: a plain title, a detail line, a size and a time. No path, no internal id of anything."""
    ordered = sorted(finding.items, key=lambda i: (i.bytes, i.newest), reverse=True)
    shown = [{"id": i.id, "title": i.label, "detail": i.detail, "bytes": i.bytes, "files": i.files,
              "last_modified": datetime.fromtimestamp(i.newest, tz=timezone.utc).isoformat() if i.newest else None}
             for i in ordered[:_MAX_PREVIEW_ITEMS]]
    return shown, len(ordered) > _MAX_PREVIEW_ITEMS
