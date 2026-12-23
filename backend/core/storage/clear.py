# core/storage/clear.py
"""
H-01: giving disk space back, for the two things that can safely be made again or are a cache.

  scratch         the files runs wrote into a conversation's scratch folder while working
  restore_points  the before-images that let a rewind put files back (and the safety copies that let a rewind be undone)

Nothing else is offered: project files are the user's work, a conversation's record is the conversation (delete the conversation),
uploads belong to the file library (its own screen and delete dialog), knowledge documents have their own delete.

Everything is "preview, then confirm": ``plan`` measures what a clear would free (read-only); ``apply`` does it. ``apply`` works
out the selection again itself and never trusts a preview. A conversation with a run in progress is skipped. The functions here
are blocking disk work: the API runs them in a worker thread (Q-10).

Scratch: the contents of the folder go, the folder itself and the ``.project_link`` redirect of a promoted conversation stay (EVA
looks for both). Links are removed, never followed. Restore points: the conversation's ``restore/`` folder is removed under the
store's own lock; the next write simply starts a new store, and the rewind dialog already reports a missing point as such.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import shutil
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from core.storage import usage

logger = logging.getLogger(__name__)

SCRATCH = "scratch"
RESTORE_POINTS = "restore_points"
KINDS = (SCRATCH, RESTORE_POINTS)
KEEP_IN_SCRATCH = {".project_link"}


@dataclass
class Target:
    """One conversation: where its scratch folder(s) and restore store are."""
    conversation_id: str
    project_id: Optional[str]
    title: Optional[str]
    scratch_dirs: List[pathlib.Path] = field(default_factory=list)
    restore_dir: Optional[pathlib.Path] = None


def _workspace_user_root(user_id: str) -> pathlib.Path:
    from config.settings import WORKSPACE_ROOT  # noqa: PLC0415
    return pathlib.Path(WORKSPACE_ROOT) / str(user_id)


def locate(user_id: str, conversation_id: str, project_id: Optional[str], title: Optional[str] = None) -> Target:
    """Where a conversation's scratch folder(s) and restore store are on disk (nothing is created)."""
    from core.record import layout  # noqa: PLC0415
    root = _workspace_user_root(user_id)
    cid = layout.safe_name(conversation_id)
    flat = root / "conversations" / cid
    candidates = [flat]
    if project_id:
        candidates.append(root / "projects" / layout.safe_name(project_id) / "conversations" / cid)
    link = flat / ".project_link"
    if link.is_file():                                              # a promoted conversation: its scratch moved to the project
        try:
            linked = json.loads(link.read_text(encoding="utf-8")).get("project_id")
            if linked:
                candidates.append(root / "projects" / layout.safe_name(linked) / "conversations" / cid)
        except Exception:
            pass
    seen, dirs = set(), []
    for c in candidates:
        key = os.path.normcase(str(c))
        if key not in seen and c.is_dir() and not c.is_symlink():
            seen.add(key)
            dirs.append(c)
    restore = layout.conversation_folder(user_id, conversation_id, project_id) / "restore"
    return Target(conversation_id, project_id, title, dirs, restore if restore.is_dir() else None)


def _measure(paths: Iterable[pathlib.Path], budget: usage.Budget, exclude_top: Iterable[str] = ()) -> usage.Measure:
    total = usage.Measure()
    for p in paths:
        total.add(usage.measure_tree(p, budget, exclude_top))
    return total


def measure(target: Target, kinds: Iterable[str], budget: usage.Budget) -> Dict[str, dict]:
    """{kind: {bytes, files, last_modified (epoch or 0), truncated}} for the kinds asked for."""
    out: Dict[str, dict] = {}
    if SCRATCH in kinds:
        m = _measure(target.scratch_dirs, budget, exclude_top=KEEP_IN_SCRATCH)
        out[SCRATCH] = {"bytes": m.bytes, "files": m.files, "newest": m.newest, "truncated": m.truncated}
    if RESTORE_POINTS in kinds:
        m = _measure([target.restore_dir] if target.restore_dir else [], budget)
        out[RESTORE_POINTS] = {"bytes": m.bytes, "files": m.files, "newest": m.newest, "truncated": m.truncated}
    return out


def older_than(measured: Dict[str, dict], kinds: Iterable[str], cutoff: float) -> Dict[str, dict]:
    """Keep the kinds that hold something and whose newest file is older than the cutoff (epoch seconds)."""
    return {k: v for k, v in measured.items() if k in kinds and v["files"] and v["newest"] < cutoff}


def _remove_entry(entry: os.DirEntry, errors: List[str]) -> None:
    try:
        if usage._is_link(entry):
            try:
                os.unlink(entry.path)
            except OSError:
                os.rmdir(entry.path)                                # a junction
        elif entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path)
        else:
            os.unlink(entry.path)
    except OSError as exc:
        errors.append(f"{entry.name}: {exc}")


def clear_scratch(dirs: Iterable[pathlib.Path]) -> Tuple[int, int, List[str]]:
    """Remove what is inside the scratch folders (not the folders, not .project_link). Returns (bytes, files, errors)."""
    before = _measure(dirs, usage.Budget(max_entries=10_000_000, max_seconds=600), exclude_top=KEEP_IN_SCRATCH)
    errors: List[str] = []
    for d in dirs:
        try:
            with os.scandir(d) as it:
                entries = [e for e in it if e.name not in KEEP_IN_SCRATCH]
        except OSError as exc:
            errors.append(f"{d.name}: {exc}")
            continue
        for entry in entries:
            _remove_entry(entry, errors)
    after = _measure(dirs, usage.Budget(max_entries=10_000_000, max_seconds=600), exclude_top=KEEP_IN_SCRATCH)
    return max(before.bytes - after.bytes, 0), max(before.files - after.files, 0), errors


def clear_restore_points(restore_dir: Optional[pathlib.Path]) -> Tuple[int, int, List[str]]:
    """Remove the conversation's restore store under its own lock. Returns (bytes, files, errors)."""
    if restore_dir is None or not restore_dir.is_dir():
        return 0, 0, []
    from core.restore.store import RestoreStore  # noqa: PLC0415
    before = usage.measure_tree(restore_dir, usage.Budget(max_entries=10_000_000, max_seconds=600))
    errors: List[str] = []
    store = RestoreStore(restore_dir.parent)
    with store._lock:
        try:
            shutil.rmtree(restore_dir)
        except OSError as exc:
            errors.append(f"restore: {exc}")
    after = usage.measure_tree(restore_dir, usage.Budget(max_entries=10_000_000, max_seconds=600)) if restore_dir.exists() else usage.Measure()
    return max(before.bytes - after.bytes, 0), max(before.files - after.files, 0), errors


def apply_to(target: Target, kinds: Iterable[str]) -> Dict[str, dict]:
    """Clear the given kinds of one conversation. {kind: {bytes_freed, files_removed, errors}}."""
    out: Dict[str, dict] = {}
    if SCRATCH in kinds:
        freed, files, errors = clear_scratch(target.scratch_dirs)
        out[SCRATCH] = {"bytes_freed": freed, "files_removed": files, "errors": errors}
    if RESTORE_POINTS in kinds:
        freed, files, errors = clear_restore_points(target.restore_dir)
        out[RESTORE_POINTS] = {"bytes_freed": freed, "files_removed": files, "errors": errors}
    return out


def cutoff_for(days: int, now: Optional[float] = None) -> float:
    return (time.time() if now is None else now) - max(int(days), 0) * 86400


def select(user_id: str, rows: Iterable[Tuple[str, Optional[str], Optional[str]]], kinds: Iterable[str],
           cutoff: Optional[float], budget: usage.Budget) -> List[Tuple[Target, Dict[str, dict]]]:
    """
    For each conversation row (id, title, project_id): where its files are and what a clear of ``kinds`` would take. A kind that
    holds nothing is left out, and with a cutoff (older-than selection) so is one whose newest file is newer than it. Read-only.
    """
    kinds = tuple(kinds)
    chosen: List[Tuple[Target, Dict[str, dict]]] = []
    for conversation_id, title, project_id in rows:
        if budget.stop.is_set():
            break
        target = locate(user_id, conversation_id, project_id, title)
        measured = measure(target, kinds, budget)
        measured = older_than(measured, kinds, cutoff) if cutoff is not None else {k: v for k, v in measured.items() if v["files"]}
        if measured:
            chosen.append((target, measured))
    return chosen


def apply_selection(chosen: List[Tuple[Target, Dict[str, dict]]]) -> List[dict]:
    """Clear what ``select`` chose. One entry per conversation with what each kind freed."""
    results = []
    for target, measured in chosen:
        done = apply_to(target, list(measured))
        results.append({"conversation_id": target.conversation_id, "name": target.title, "project_id": target.project_id, **done})
    return results
