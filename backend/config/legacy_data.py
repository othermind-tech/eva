# config/legacy_data.py
"""
A one-time copy of EVA's data from the old data folder into the new one (2026-12-18, P-31, option A).

Why: until now the desktop app kept the backend's data in Electron's own folder (``%APPDATA%\\EVA``). An MSIX package
redirects new writes under AppData into the package and removes them when the app is uninstalled; a folder in the user's home directory
is not redirected. So the application now passes a new data folder (``EVA_CONFIG_DIR``, ``%USERPROFILE%\\.eva`` by default) and, for an
install that has data in the old place, the old folder as ``EVA_LEGACY_DATA_DIR``. On the first start this module copies what EVA itself
owns, and nothing else:

    eva.db (SQLite's own backup, then checked), eva.env, transcripts/ (the conversation records), trash/, tools/custom/

NOT copied: logs, backups and pre-migration copies, capability caches, run-state markers, the instance lock and everything Electron
keeps in that folder (caches, saved browser settings). They are rebuilt, regenerable, or the old folder still holds them.

Rules (each one is tested):
  * The old folder is never changed or deleted: this is a copy, the original stays as the way back.
  * Nothing already in the new folder is overwritten; a new folder that already has a database is left alone.
  * Items are staged beside the target and renamed into place, the database last, and ``legacy-copy.json`` is written only after the
    database is in place. A crash leaves whole items or none, never half a folder, and the next start tries again.
  * An old EVA that is still running (its instance lock is held) stops this start, like a second backend does (exit code 73).
  * Any other failure (full disk, a damaged old database) does not lose anything and does not start EVA on an empty folder: this process
    carries on on the OLD folder, loudly, and the copy is tried again at the next start.

Light on purpose (standard library only, no settings import): it runs before config/settings.py resolves any path, from the packaged entry
point (entrypoint.py) and from config/env_file.py (every other entry), so that eva.env is copied BEFORE the shipped copy seeds it.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

MARKER_NAME = "legacy-copy.json"
STAGING_NAME = ".legacy-copy-staging"
DB_NAME = "eva.db"
#: What EVA owns in the old folder and is copied, in the order it is put in place (the database always last).
ITEMS = ("eva.env", "tools/custom", "transcripts", "trash")

#: The result of this process's one run (the state and what was done); main.py logs it once logging is ready.
LAST_RESULT: Optional[Dict[str, Any]] = None
_done = False


class LegacyCopyFailed(RuntimeError):
    """The copy could not be completed; nothing was put in the new folder."""


def _off() -> bool:
    return os.environ.get("EVA_LEGACY_COPY", "1").strip().lower() in ("0", "false", "no", "off")


def _tree_stats(path: Path) -> tuple[int, int]:
    """(files, bytes) of a file or a tree."""
    if path.is_file():
        return 1, path.stat().st_size
    files = size = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                size += os.path.getsize(os.path.join(root, name))
                files += 1
            except OSError:
                pass
    return files, size


def _has_data(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _result(state: str, **extra: Any) -> Dict[str, Any]:
    global LAST_RESULT
    LAST_RESULT = {"state": state, **extra}
    return LAST_RESULT


def _check_legacy_not_running(legacy: Path) -> None:
    """Raises utils.instance_lock.AlreadyRunning when a backend holds the old folder (an old EVA still open on it)."""
    if not (legacy / "eva.lock").exists():
        return                                           # a version without the lock, or never started: nothing to ask
    from utils.instance_lock import acquire  # noqa: PLC0415
    held = acquire(legacy, wait_seconds=0)               # raises AlreadyRunning
    held.release()


def _copy(new: Path, legacy: Path, items: List[str], with_db: bool) -> Dict[str, Any]:
    from utils.db_backup import _copy_and_check  # noqa: PLC0415  (SQLite's own backup, then integrity and table check)

    sizes = {rel: _tree_stats(legacy / rel) for rel in items}
    db_size = (legacy / DB_NAME).stat().st_size if with_db else 0
    total = sum(b for _f, b in sizes.values()) + db_size
    new.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(new).free
    if free < int(total * 1.2) + 16 * 1024 * 1024:
        raise LegacyCopyFailed(f"not enough free disk space for the copy ({free // 2 ** 20} MB free, {total // 2 ** 20} MB to copy)")

    staging = new / STAGING_NAME
    shutil.rmtree(staging, ignore_errors=True)           # what an earlier, interrupted attempt left
    staging.mkdir(parents=True)
    try:
        for rel in items:
            src, tmp = legacy / rel, staging / rel
            tmp.parent.mkdir(parents=True, exist_ok=True)
            if src.is_file():
                shutil.copy2(src, tmp)
            else:
                shutil.copytree(src, tmp)
            if _tree_stats(tmp) != sizes[rel]:
                raise LegacyCopyFailed(f"the copy of {rel} does not match the original (files or bytes differ)")
        if with_db:
            _copy_and_check(str(legacy / DB_NAME), staging / DB_NAME)

        for rel in items:                                # whole items, renamed into place; the database after them, last
            dest = new / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging / rel, dest)
        if with_db:
            os.replace(staging / DB_NAME, new / DB_NAME)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    info = {"state": "copied", "from": str(legacy), "items": items + ([DB_NAME] if with_db else []),
            "mb": round(total / 2 ** 20, 1), "legacy_left_in_place": True}
    marker = new / MARKER_NAME
    tmp_marker = new / (MARKER_NAME + ".tmp")
    tmp_marker.write_text(json.dumps({**info, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=2), encoding="utf-8")
    os.replace(tmp_marker, marker)
    return info


def migrate(new_dir: Optional[str] = None, legacy_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    The copy, from ``legacy_dir`` (EVA_LEGACY_DATA_DIR) into ``new_dir`` (EVA_CONFIG_DIR). Returns a dict with a ``state``:
    off, same_folder, nothing_to_copy, already_done, new_folder_has_data, copied, failed. Raises utils.instance_lock.AlreadyRunning
    when an old EVA is still running on the old folder. Never raises for anything else.
    """
    try:
        new_dir = new_dir if new_dir is not None else os.environ.get("EVA_CONFIG_DIR")
        legacy_dir = legacy_dir if legacy_dir is not None else os.environ.get("EVA_LEGACY_DATA_DIR")
        if _off():
            return _result("off", why="turned off (EVA_LEGACY_COPY=0)")
        if not new_dir or not legacy_dir:
            return _result("off", why="no old data folder given")
        new, legacy = Path(new_dir), Path(legacy_dir)
        if new.resolve() == legacy.resolve():
            return _result("same_folder")
        if not legacy.is_dir():
            return _result("nothing_to_copy", why="the old data folder does not exist")
        if (new / MARKER_NAME).exists():
            return _result("already_done")
        with_db = _has_data(legacy / DB_NAME)
        items = [rel for rel in ITEMS if (legacy / rel).exists() and not (new / rel).exists()]
        if not with_db and not items:
            return _result("nothing_to_copy", why="the old folder holds no EVA data")
        if _has_data(new / DB_NAME):
            return _result("new_folder_has_data", why="the new folder already has a database; nothing copied")
        if with_db is False:
            return _result("nothing_to_copy", why="the old folder has no database")
        _check_legacy_not_running(legacy)
        return _result(**_copy(new, legacy, items, with_db))
    except Exception as exc:  # noqa: BLE001
        from utils.instance_lock import AlreadyRunning  # noqa: PLC0415
        if isinstance(exc, AlreadyRunning):
            raise
        return _result("failed", error=f"{type(exc).__name__}: {exc}")


def _fall_back_to_legacy(legacy: Path) -> None:
    """This process runs on the old folder (the copy failed): point every path the application derives at it."""
    os.environ["EVA_CONFIG_DIR"] = str(legacy)
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + str(legacy / DB_NAME).replace("\\", "/")
    os.environ["EVA_LOG_DIR"] = str(legacy / "logs")
    try:                                                 # hold the old folder like any backend does, so a second one is refused
        from utils.instance_lock import acquire  # noqa: PLC0415
        acquire(legacy, wait_seconds=0)
    except Exception:  # noqa: BLE001
        pass


def ensure_data_folder() -> Optional[Dict[str, Any]]:
    """The call every entry makes, once per process (later calls return the same result). May raise AlreadyRunning."""
    global _done
    if _done:
        return LAST_RESULT
    _done = True
    result = migrate()
    if result["state"] == "failed":
        legacy = os.environ.get("EVA_LEGACY_DATA_DIR")
        print(f"[DATA] Could not copy EVA's data to the new folder ({result.get('error')}). Nothing was lost: EVA carries on with the "
              f"old folder {legacy} and will try the copy again at the next start.", file=sys.stderr, flush=True)
        if legacy:
            _fall_back_to_legacy(Path(legacy))
            result = _result("failed", error=result.get("error"), using=legacy)
    elif result["state"] == "copied":
        print(f"[DATA] Copied EVA's data from {result['from']} ({result['mb']} MB). The old folder was left as it was.",
              file=sys.stderr, flush=True)
    return result


def reset_for_tests() -> None:
    global _done, LAST_RESULT
    _done, LAST_RESULT = False, None
