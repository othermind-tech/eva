# core/storage/disk_guard.py
"""
H-01a: a floor under the free disk space.

EVA does not limit how much a user may store (it is a single-user desktop app and nobody else shares the disk). What it
must not do is let a run fill the machine's disk, so that nothing else on it works any more. Before an action that writes
(a file tool, a shell command, an upload) the free space of the workspace volume is compared with a floor
(``MIN_FREE_DISK_MB``, default 2 GB; 0 switches the guard off). Below the floor the action is refused with a message that
says how much is free and how to get space back; reading, listing and deleting are never refused.

The check is one ``shutil.disk_usage`` call (a system call, no walk), cheap enough for every write. A volume that cannot be
measured never blocks anything: the guard fails open and logs it once.
"""

from __future__ import annotations

import logging
import os
import shutil
from typing import Optional

logger = logging.getLogger(__name__)

_MB = 1024 * 1024
_warned_unmeasurable = False


def floor_bytes() -> int:
    from config.settings import MIN_FREE_DISK_MB  # noqa: PLC0415
    return max(int(MIN_FREE_DISK_MB), 0) * _MB


def usage(path: Optional[str] = None) -> Optional[dict]:
    """{free_bytes, total_bytes} of the volume holding ``path`` (the workspace root by default); None if it cannot be measured."""
    global _warned_unmeasurable
    from config.settings import WORKSPACE_ROOT  # noqa: PLC0415
    target = str(path or WORKSPACE_ROOT)
    try:
        while target and not os.path.exists(target):          # the folder may not exist yet: measure the closest parent
            parent = os.path.dirname(target)
            if parent == target:
                break
            target = parent
        total, _used, free = shutil.disk_usage(target)
        return {"free_bytes": int(free), "total_bytes": int(total)}
    except Exception:
        if not _warned_unmeasurable:
            _warned_unmeasurable = True
            logger.warning("[DISK] free space could not be measured; the free-disk guard is not applied", exc_info=True)
        return None


def below_floor(path: Optional[str] = None) -> Optional[dict]:
    """None when there is enough room (or the guard is off or the disk cannot be measured), else {free_bytes, floor_bytes}."""
    floor = floor_bytes()
    if floor <= 0:
        return None
    info = usage(path)
    if info is None or info["free_bytes"] >= floor:
        return None
    return {"free_bytes": info["free_bytes"], "floor_bytes": floor}


def refusal_message(state: dict) -> str:
    return (f"Not enough free disk space: {state['free_bytes'] // _MB} MB free, EVA keeps at least "
            f"{state['floor_bytes'] // _MB} MB free. Free some space (delete files or conversations you no longer need), "
            "then try again.")


def check(path: Optional[str] = None) -> Optional[str]:
    """The refusal message when a write must not start, else None."""
    state = below_floor(path)
    return refusal_message(state) if state else None


async def require_free_disk() -> None:
    """A FastAPI dependency for the upload routes: HTTP 507 (Insufficient Storage) below the floor."""
    from fastapi import HTTPException  # noqa: PLC0415
    message = check()
    if message:
        raise HTTPException(status_code=507, detail=message)
