# core/restore/capture.py
"""
Taking a before-image of a path (TR-09). Blocking functions: the hook runs them in a worker thread.

What is saved, once per turn per path (the first change in a turn is the one a rewind needs):
  a file that exists        -> its content, hashed and stored once
  a path that does not exist -> "absent" (a rewind deletes what EVA created)
  a folder                  -> "dir", and every file below it (a recursive delete), within the caps
  anything else             -> "no_image" with the reason, and the edit goes ahead (decision row 13): a protected
                               (secret-like) file, a file over the size limit, a full store, a symlink, an unreadable file

A protected path is NEVER read here (decision row 14): its row says "protected", so the dialog can list it as "not restored"
without the content ever being copied.

"""

from __future__ import annotations

import logging
import os
import stat as _stat
from typing import Optional, Sequence, Tuple

import config.settings as _settings
from core.restore.store import RestoreStore, hash_file, path_key

logger = logging.getLogger(__name__)

REASON_PROTECTED = "protected"
REASON_TOO_LARGE = "too_large"
REASON_STORE_FULL = "store_full"
REASON_SYMLINK = "symlink"
REASON_UNREADABLE = "unreadable"
REASON_DIR_TOO_BIG = "dir_too_big"
REASON_FAILED = "capture_failed"
REASON_SHELL = "changed_by_shell"          # a shell command changed it and no before-image existed (shell.py)

REASON_TEXT = {
    REASON_PROTECTED: "a protected (secret-like) file; its content is never copied",
    REASON_TOO_LARGE: "larger than the restore-point size limit",
    REASON_STORE_FULL: "the restore store of this conversation is full",
    REASON_SYMLINK: "a link, not followed",
    REASON_UNREADABLE: "could not be read",
    REASON_DIR_TOO_BIG: "a folder too large to save",
    REASON_FAILED: "the restore point could not be saved",
    REASON_SHELL: "changed by a shell command that was not tracked before it ran",
}


def is_protected(path: str, user_patterns: Optional[Sequence[str]]) -> bool:
    try:
        from core.security import protected_paths  # noqa: PLC0415
        return protected_paths.check(path, list(user_patterns or [])) is not None
    except Exception:
        # A matcher that fails must not let a secret be copied: treat the path as protected.
        logger.warning("Protected-path check failed; treating %s as protected", path, exc_info=True)
        return True


def current_state(path: str) -> Tuple[str, Optional[str]]:
    """What a path holds now: ("file", hash), ("absent", None), ("dir", None) or ("other", None) for a link or odd file."""
    try:
        if os.path.islink(path):
            return "other", None
        if os.path.isdir(path):
            return "dir", None
        if os.path.isfile(path):
            digest = hash_file(path)
            return ("file", digest) if digest is not None else ("other", None)
        if os.path.lexists(path):
            return "other", None
        return "absent", None
    except OSError:
        return "other", None


def _save_file(store: RestoreStore, anchor: int, path: str, *, tool, call_id, execution_id, user_patterns) -> str:
    if is_protected(path, user_patterns):
        store.save(anchor, path, "no_image", reason=REASON_PROTECTED, tool=tool, call_id=call_id, execution_id=execution_id)
        return REASON_PROTECTED
    try:
        st = os.stat(path)
    except OSError:
        store.save(anchor, path, "no_image", reason=REASON_UNREADABLE, tool=tool, call_id=call_id, execution_id=execution_id)
        return REASON_UNREADABLE
    if st.st_size > _settings.RESTORE_MAX_FILE_BYTES:
        store.save(anchor, path, "no_image", reason=REASON_TOO_LARGE, size=st.st_size, tool=tool, call_id=call_id,
                   execution_id=execution_id)
        return REASON_TOO_LARGE
    if store.stored_bytes() + st.st_size > _settings.RESTORE_MAX_STORE_BYTES:
        store.save(anchor, path, "no_image", reason=REASON_STORE_FULL, size=st.st_size, tool=tool, call_id=call_id,
                   execution_id=execution_id)
        return REASON_STORE_FULL
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        store.save(anchor, path, "no_image", reason=REASON_UNREADABLE, tool=tool, call_id=call_id, execution_id=execution_id)
        return REASON_UNREADABLE
    store.save(anchor, path, "file", data=data, mode=_stat.S_IMODE(st.st_mode), tool=tool, call_id=call_id,
               execution_id=execution_id)
    return "file"


def _save_dir(store: RestoreStore, anchor: int, path: str, *, tool, call_id, execution_id, user_patterns) -> str:
    """A folder about to be deleted: a row for the folder, and one for each file and sub-folder inside, within the caps."""
    files, total = 0, 0
    todo = []
    try:
        for root, dirs, names in os.walk(path, followlinks=False):
            todo.append(("dir", root))
            for name in names:
                full = os.path.join(root, name)
                files += 1
                try:
                    total += os.lstat(full).st_size
                except OSError:
                    pass
                todo.append(("file", full))
                if files > _settings.RESTORE_MAX_DIR_FILES or total > _settings.RESTORE_MAX_DIR_BYTES:
                    store.save(anchor, path, "no_image", reason=REASON_DIR_TOO_BIG, tool=tool, call_id=call_id,
                               execution_id=execution_id)
                    return REASON_DIR_TOO_BIG
    except OSError:
        store.save(anchor, path, "no_image", reason=REASON_UNREADABLE, tool=tool, call_id=call_id, execution_id=execution_id)
        return REASON_UNREADABLE
    for kind, item in todo:
        if kind == "dir":
            store.save(anchor, item, "dir", tool=tool, call_id=call_id, execution_id=execution_id)
        elif os.path.islink(item):
            store.save(anchor, item, "no_image", reason=REASON_SYMLINK, tool=tool, call_id=call_id, execution_id=execution_id)
        else:
            _save_file(store, anchor, item, tool=tool, call_id=call_id, execution_id=execution_id, user_patterns=user_patterns)
    return "dir"


def capture_path(store: RestoreStore, anchor: int, path: str, *, tool: Optional[str] = None, call_id: Optional[str] = None,
                 execution_id: Optional[str] = None, user_patterns: Optional[Sequence[str]] = None) -> str:
    """
    Save the before-image of ``path`` unless this turn already did. Returns the state saved ("file", "absent", "dir"), a
    "no_image" reason, or "already" when the turn had a row for it. Blocking; raises only on a store failure.
    """
    if store.has_capture(anchor, path):
        return "already"
    kw = dict(tool=tool, call_id=call_id, execution_id=execution_id)
    if os.path.islink(path):
        store.save(anchor, path, "no_image", reason=REASON_SYMLINK, **kw)
        return REASON_SYMLINK
    if os.path.isdir(path):
        return _save_dir(store, anchor, path, user_patterns=user_patterns, **kw)
    if os.path.isfile(path):
        return _save_file(store, anchor, path, user_patterns=user_patterns, **kw)
    if os.path.lexists(path):
        store.save(anchor, path, "no_image", reason=REASON_UNREADABLE, **kw)
        return REASON_UNREADABLE
    # A path that does not exist yet: a rewind deletes what EVA creates. (A protected path is still recorded as such, so
    # the dialog lists it, but "absent" holds no secret, so it needs no special case.)
    if is_protected(path, user_patterns):
        store.save(anchor, path, "no_image", reason=REASON_PROTECTED, **kw)
        return REASON_PROTECTED
    store.save(anchor, path, "absent", **kw)
    return "absent"


def refresh_last_state(store: RestoreStore, path: str, anchor: Optional[int], *, user_patterns: Optional[Sequence[str]] = None) -> None:
    """After a tool ran: remember what EVA left the path holding, so a later restore can tell if someone else changed it."""
    if os.path.isdir(path) and not os.path.islink(path):
        # A folder: remember each file that is still below it. (A deleted folder is covered by its children's capture rows.)
        for root, _dirs, names in os.walk(path, followlinks=False):
            for name in names:
                refresh_last_state(store, os.path.join(root, name), anchor, user_patterns=user_patterns)
        return
    if is_protected(path, user_patterns):
        return                                 # never hashed or read: a protected file is "not restored" anyway
    state, digest = current_state(path)
    if state == "other":
        return
    store.set_last(path, state, digest, anchor)


def child_keys(store: RestoreStore, anchor: int, path: str) -> list:
    """The capture rows of a deleted folder's contents (used to refresh their last state after the delete)."""
    root = path_key(path)
    return [r for r in store.manifest(anchors=[anchor]) if r["key"].startswith(root)]
