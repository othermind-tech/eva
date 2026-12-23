# core/defaults/state.py
"""
What each user did with EVA's defaults (ORG-01): the small registry that keeps a deleted default deleted through every sync and update.

One JSON file per user, ``<user root>/defaults_state.json`` (with the user's other EVA data; it is read where code cannot wait, e.g. when the
skill list is built). Per default (by its internal id ``eva-default:<kind>:<name>``):
  state      installed | deleted (the user deleted it: never installed again until they restore it) | clash (the user has an item of
             their own with that name: the default is not installed for them, and they were told)
  version    the version installed (the hash of its content)
  settings   what the user set on it without copying it (agent: enabled, model, provider, max_steps; skill and mcp: enabled); a pack update
             never overwrites these

Writes are atomic (a temporary file, then a rename) and serialised in this process.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import pathlib
import tempfile
import threading
import time
from typing import Any, Dict, Iterator, Optional

logger = logging.getLogger(__name__)

INSTALLED, DELETED, CLASH = "installed", "deleted", "clash"
FILE_NAME = "defaults_state.json"
SETTABLE = {"agent": ("enabled", "model", "provider", "max_steps"), "skill": ("enabled",), "mcp": ("enabled",)}

_lock = threading.Lock()
# A sync changes many entries; while it runs, one user's reads and changes go to an in-memory copy, written once at its end (only the
# entries that changed are merged into the file, so a change made elsewhere meanwhile is kept). See batch().
_batches: Dict[str, Dict[str, Any]] = {}


def _path(user_id: str) -> pathlib.Path:
    from utils.workspace import get_user_root  # noqa: PLC0415
    return pathlib.Path(get_user_root(user_id)) / FILE_NAME


def read(user_id: str) -> Dict[str, Dict[str, Any]]:
    """Every default's entry for this user, by internal id ({} for a user the sync has not seen). Never raises."""
    b = _batches.get(user_id)
    if b is not None:
        return dict(b["items"])
    return _read_file(user_id)


def _read_file(user_id: str) -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(_path(user_id).read_text(encoding="utf-8"))
        items = data.get("items")
        return items if isinstance(items, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("[DEFAULTS] The defaults registry of user %s cannot be read; treating it as empty", user_id, exc_info=True)
        return {}


def entry(user_id: str, item_id: str) -> Optional[Dict[str, Any]]:
    return read(user_id).get(item_id)


def write(user_id: str, items: Dict[str, Dict[str, Any]]) -> None:
    path = _path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".defaults_state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"format": 1, "items": items}, fh, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def update(user_id: str, item_id: str, **changes: Any) -> Dict[str, Any]:
    """Change one entry (``settings`` is merged, not replaced; ``settings=None`` clears it). Returns the entry as written."""
    with _lock:
        b = _batches.get(user_id)
        items = b["items"] if b is not None else _read_file(user_id)
        current = dict(items.get(item_id) or {})
        if "settings" in changes:
            new = changes.pop("settings")
            current["settings"] = {} if new is None else {**(current.get("settings") or {}), **new}
        current.update(changes)
        current["updated_at"] = time.time()
        items[item_id] = current
        if b is not None:
            b["changed"].add(item_id)
            b["removed"].discard(item_id)
        else:
            write(user_id, items)
        return current


def remove(user_id: str, item_id: str) -> None:
    with _lock:
        b = _batches.get(user_id)
        if b is not None:
            if b["items"].pop(item_id, None) is not None:
                b["removed"].add(item_id)
                b["changed"].discard(item_id)
            return
        items = _read_file(user_id)
        if items.pop(item_id, None) is not None:
            write(user_id, items)


@contextlib.contextmanager
def batch(user_id: str) -> Iterator[None]:
    """Hold one user's entries in memory and write them once at the end (nested calls join the outer one)."""
    with _lock:
        if user_id in _batches:
            outer = True
        else:
            outer = False
            _batches[user_id] = {"items": _read_file(user_id), "changed": set(), "removed": set()}
    if outer:
        yield
        return
    try:
        yield
    finally:
        with _lock:
            b = _batches.pop(user_id)
            if b["changed"] or b["removed"]:
                current = _read_file(user_id)
                for iid in b["changed"]:
                    current[iid] = b["items"][iid]
                for iid in b["removed"]:
                    current.pop(iid, None)
                write(user_id, current)


def hidden_skills(user_id: str) -> set:
    """The default skills this user does not get: deleted, turned off, or not installed because of a clash."""
    from core.defaults.pack import ID_PREFIX  # noqa: PLC0415
    out = set()
    for iid, e in read(user_id).items():
        if not iid.startswith(f"{ID_PREFIX}:skill:"):
            continue
        if e.get("state") in (DELETED, CLASH) or (e.get("settings") or {}).get("enabled") is False:
            out.add(iid.split(":", 2)[2])
    return out
