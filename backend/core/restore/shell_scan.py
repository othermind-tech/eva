# core/restore/shell_scan.py
"""
Shell coverage (TR-09, decision row 16): a command can change any file, so the included folders are scanned before and
after each shell call and the two scans are compared.

  created   -> an "absent" before-image: a rewind deletes it
  modified / deleted -> restorable only when the content was known before the command ran, which is the opt-in baseline
                (RESTORE_BASELINE_ENABLED: the content of the scanned files is saved, within the caps); without it the file is
                listed as "changed by a shell command, not restored" (a pre-existing, never-tracked file that a command
                overwrites cannot be recovered; this is the gap the baseline closes, and it is stated in the dialog)

Included folders (spec 6.2): the conversation's own scratch folder, and the active project's folder. A file outside them is
covered only when a file tool changed it. A scan stops at RESTORE_SCAN_MAX_FILES files and says so; the usual dependency and
cache folders are skipped. Files are compared by size and modification time (nanoseconds), never by reading them, except
for the baseline.

"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import config.settings as _settings
from core.restore import capture as _capture
from core.restore.store import RestoreStore, path_key

logger = logging.getLogger(__name__)


@dataclass
class Scan:
    files: Dict[str, Tuple[str, int, int]] = field(default_factory=dict)      # key -> (path, size, mtime_ns)
    truncated: bool = False
    roots: List[str] = field(default_factory=list)


def roots_for(execution) -> List[str]:
    """The folders a shell call is scanned in: the conversation's scratch folder and the active project's folder."""
    roots: List[str] = []
    try:
        from utils.workspace import get_conversation_dir  # noqa: PLC0415
        user_id = getattr(execution, "user_id", None)
        conversation_id = getattr(execution, "conversation_id", None)
        if user_id and conversation_id:
            roots.append(str(get_conversation_dir(user_id, conversation_id, getattr(execution, "parent_project_id", None))))
    except Exception:
        logger.debug("No scratch folder to scan", exc_info=True)
    project_ws = getattr(execution, "project_workspace", None)
    if project_ws and os.path.isdir(project_ws):
        roots.append(str(project_ws))
    seen, out = set(), []
    for r in roots:
        k = path_key(r)
        if k not in seen and not any(k.startswith(s + os.sep) for s in seen):
            seen.add(k)
            out.append(r)
    return out


def _is_scratch(parent: str, name: str) -> bool:
    from core.scratch import is_scratch_dir  # noqa: PLC0415
    return is_scratch_dir(parent, name)


def take(roots: Sequence[str]) -> Scan:
    scan = Scan(roots=list(roots))
    skip = set(_settings.RESTORE_SCAN_SKIP_DIRS)
    limit = _settings.RESTORE_SCAN_MAX_FILES
    stack = [r for r in roots if os.path.isdir(r)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name in skip or _is_scratch(current, entry.name):     # P-27: scratch is throwaway
                                continue
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            if len(scan.files) >= limit:
                                scan.truncated = True
                                return scan
                            st = entry.stat(follow_symlinks=False)
                            scan.files[path_key(entry.path)] = (os.path.abspath(entry.path), st.st_size, st.st_mtime_ns)
                    except OSError:
                        continue
        except OSError:
            continue
    return scan


@dataclass
class Diff:
    created: List[str] = field(default_factory=list)
    modified: List[str] = field(default_factory=list)
    deleted: List[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.created or self.modified or self.deleted)


def diff(before: Scan, after: Scan) -> Diff:
    out = Diff()
    for key, (path, size, mtime) in after.files.items():
        old = before.files.get(key)
        if old is None:
            out.created.append(path)
        elif old[1] != size or old[2] != mtime:
            out.modified.append(path)
    for key, (path, _size, _mtime) in before.files.items():
        if key not in after.files:
            out.deleted.append(path)
    return out


def update_baseline(store: RestoreStore, scan: Scan) -> int:
    """Opt-in: save the content of the scanned files that the baseline does not hold yet (or holds in another version)."""
    if not _settings.RESTORE_BASELINE_ENABLED:
        return 0
    known = store.baseline_all()
    total_bytes = sum(v["size"] for v in known.values())
    count = len(known)
    saved = 0
    for key, (path, size, mtime) in scan.files.items():
        row = known.get(key)
        if row is not None and row["size"] == size and row["mtime_ns"] == mtime:
            continue
        if size > _settings.RESTORE_MAX_FILE_BYTES or (row is None and (
                count >= _settings.RESTORE_MAX_DIR_FILES or total_bytes + size > _settings.RESTORE_MAX_DIR_BYTES)):
            continue
        if store.stored_bytes() + size > _settings.RESTORE_MAX_STORE_BYTES:
            break
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            store.baseline_put(path, size, mtime, data)
        except OSError:
            continue
        if row is None:
            count += 1
            total_bytes += size
        saved += 1
    return saved


def record_changes(store: RestoreStore, anchor: int, change: Diff, *, tool: str, call_id: str, execution_id: Optional[str],
                   user_patterns: Optional[Sequence[str]]) -> Dict[str, List[str]]:
    """
    Turn a diff into before-images. A turn's first row for a path wins, so a file a file tool already saved is untouched.
    Returns the paths by what became of them: created, restorable, not_restored (with the file list a dialog shows).
    """
    kw = dict(tool=tool, call_id=call_id, execution_id=execution_id)
    result: Dict[str, List[str]] = {"created": [], "restorable": [], "not_restored": []}
    baseline = store.baseline_all() if _settings.RESTORE_BASELINE_ENABLED else {}
    for path in change.created:
        if _capture.is_protected(path, user_patterns):
            store.save(anchor, path, "no_image", reason=_capture.REASON_PROTECTED, **kw)
            result["not_restored"].append(path)
        elif store.save(anchor, path, "absent", **kw) or store.has_capture(anchor, path):
            result["created"].append(path)
    for path in change.modified + change.deleted:
        if store.has_capture(anchor, path):
            result["restorable"].append(path)
            continue
        if _capture.is_protected(path, user_patterns):
            store.save(anchor, path, "no_image", reason=_capture.REASON_PROTECTED, **kw)
            result["not_restored"].append(path)
            continue
        row = baseline.get(path_key(path))
        data = store.get_blob(row["hash"]) if row else None
        if data is not None:
            store.save(anchor, path, "file", data=data, **kw)
            result["restorable"].append(path)
        else:
            store.save(anchor, path, "no_image", reason=_capture.REASON_SHELL, **kw)
            result["not_restored"].append(path)
    return result
