# core/record/fork_files.py
"""
The scratch folder of a forked conversation (TR-08).

A conversation with no project keeps the files it works on in a folder of its own. A fork gets a COPY of that folder, once,
and from then on the two are separate: nothing the parent does later reaches the fork and nothing the fork does reaches the parent
(deleting or changing either leaves the other alone, as decision 11 of the TR-07 spec says). A project conversation shares the
project's folder instead, so nothing is copied for it.

The copy is taken as the folder is NOW and then rolled back to how it was at the fork point, using the parent's restore points
(TR-09): files EVA changed after that point go back to their earlier content, files it created after that point are removed.
The parent's folder is only read. A file a shell command changed with no earlier copy of its content cannot be rolled back; it is
listed as "may differ".

Left out of the copy: dependency and cache folders (RESTORE_SCAN_SKIP_DIRS), links, protected (secret-like) files, a file over
RESTORE_MAX_FILE_BYTES, and everything past FORK_COPY_MAX_BYTES / RESTORE_SCAN_MAX_FILES. The result says what was left out.

"""

from __future__ import annotations

import logging
import os
import shutil
from typing import Any, Dict, List, Optional

import config.settings as _settings
from core.record import view
from core.record.backend import StreamRef
from core.restore import capture as _capture
from core.restore import effects as _effects
from core.restore.hook import store_for
from core.restore.store import path_key

logger = logging.getLogger(__name__)

_SKIP_FILES = frozenset({".project_link"})


def _inside(path: str, root: str) -> Optional[str]:
    """The path relative to ``root``, or None when it is not inside it."""
    p, r = path_key(path), path_key(root)
    if p == r or not p.startswith(r + os.sep):
        return None
    return os.path.relpath(os.path.abspath(path), os.path.abspath(root))


def _copy(src: str, dst: str, user_patterns: List[str]) -> Dict[str, Any]:
    skip_dirs = set(_settings.RESTORE_SCAN_SKIP_DIRS)
    out: Dict[str, Any] = {"copied": 0, "bytes": 0, "skipped_protected": [], "skipped_large": 0, "skipped_other": 0, "truncated": False}
    max_bytes, max_files = int(_settings.FORK_COPY_MAX_BYTES), int(_settings.RESTORE_SCAN_MAX_FILES)
    for root, dirs, names in os.walk(src, followlinks=False):
        # P-27: a fork starts with empty scratch (throwaway, and named after the parent chat)
        from core.scratch import is_scratch_dir  # noqa: PLC0415
        dirs[:] = [d for d in dirs if d not in skip_dirs and not os.path.islink(os.path.join(root, d)) and not is_scratch_dir(root, d)]
        rel_root = os.path.relpath(root, src)
        target_root = dst if rel_root == "." else os.path.join(dst, rel_root)
        os.makedirs(target_root, exist_ok=True)
        for name in names:
            path = os.path.join(root, name)
            if name in _SKIP_FILES or os.path.islink(path):
                out["skipped_other"] += 1
                continue
            if _capture.is_protected(path, user_patterns):
                out["skipped_protected"].append(os.path.relpath(path, src))
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                out["skipped_other"] += 1
                continue
            if size > _settings.RESTORE_MAX_FILE_BYTES:
                out["skipped_large"] += 1
                continue
            if out["copied"] >= max_files or out["bytes"] + size > max_bytes:
                out["truncated"] = True
                out["skipped_large"] += 1
                continue
            try:
                shutil.copy2(path, os.path.join(target_root, name))
            except OSError:
                out["skipped_other"] += 1
                continue
            out["copied"] += 1
            out["bytes"] += size
    return out


def _roll_back(src_ref: StreamRef, src: str, dst: str, from_seq: int) -> Dict[str, Any]:
    """Put the COPY back to how it was before the turn at ``from_seq``. The parent's folder and restore store are only read."""
    from core.restore import service  # noqa: PLC0415
    out: Dict[str, Any] = {"rolled_back": 0, "may_differ": []}
    store = store_for(src_ref)
    if store is None or not store.exists():
        rows = []
    else:
        rows = store.captures_from(from_seq, service.live_anchors(src_ref))
    for row in rows:
        rel = _inside(row["path"], src)
        if rel is None:
            continue                                            # a file outside the scratch folder is not part of the copy
        target = os.path.join(dst, rel)
        state = row["state"]
        try:
            if state == "file":
                data = store.get_blob(row["hash"])
                if data is None:
                    out["may_differ"].append(rel)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as fh:
                    fh.write(data)
            elif state == "absent":
                if os.path.isfile(target):
                    os.remove(target)
            elif state == "dir":
                os.makedirs(target, exist_ok=True)
            else:                                                # no_image: nothing to roll back to
                out["may_differ"].append(rel)
                continue
            out["rolled_back"] += 1
        except OSError:
            out["may_differ"].append(rel)
    # A shell command that changed files nobody had a copy of: listed, not guessed.
    for rec in _effects_after(src_ref, from_seq):
        canon = rec.get("canon") or {}
        if canon.get("kind") == "shell":
            for path in canon.get("not_restored") or []:
                rel = _inside(path, src)
                if rel and rel not in out["may_differ"]:
                    out["may_differ"].append(rel)
    return out


def _effects_after(ref: StreamRef, from_seq: int):
    return _effects.live_effects(ref, from_seq)


def copy_scratch_folder(src_ref: StreamRef, *, user_id: str, new_conversation_id: str, next_turn_seq: Optional[int],
                        user_patterns: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Copy the parent's scratch folder into the fork's and roll the copy back to the fork point. ``next_turn_seq`` is the first turn
    after the fork point in the parent (None when the fork is from the last turn: nothing to roll back). Blocking. Never raises:
    a failure is reported in the result (``error``) and the fork goes on without files.
    """
    from utils.workspace import get_conversation_dir  # noqa: PLC0415
    result: Dict[str, Any] = {"copied": 0, "bytes": 0, "skipped_protected": [], "skipped_large": 0, "skipped_other": 0,
                              "truncated": False, "rolled_back": 0, "may_differ": [], "error": None}
    src = str(get_conversation_dir(user_id, src_ref.conversation_id))
    dst = str(get_conversation_dir(user_id, new_conversation_id))
    try:
        if not os.path.isdir(src):
            return result
        result.update(_copy(src, dst, list(user_patterns or [])))
        if next_turn_seq is not None:
            result.update(_roll_back(src_ref, src, dst, next_turn_seq))
        # whatever was rolled back is now as the history says; an empty folder tree of removed files stays (harmless)
    except Exception as exc:                                    # noqa: BLE001 - the fork must not fail because of its files
        logger.warning("Could not copy the scratch folder of a fork", exc_info=True)
        shutil.rmtree(dst, ignore_errors=True)
        result["error"] = str(exc)[:200]
        result["copied"] = result["bytes"] = result["rolled_back"] = 0
    return result
