# core/record/layout.py
"""
Where a conversation's record lives on disk (TR-07).

    {root}/{user}/conversations/{conversation}/                          a conversation with no project
    {root}/{user}/projects/{project}/conversations/{conversation}/       a project conversation
    {root}/{user}/daemons/{daemon}/runs/{run}/                           one folder per daemon run
    <conversation folder>/lanes/{tool_call_id}/                          a subagent's work

The root is ``config.settings.TRANSCRIPTS_DIR`` (the app-data root next to the database and logs), never the
workspace: the agent can write to the workspace and the record must be out of its reach.

A conversation can be linked to a project after it was created, so the folder is found rather than assumed:
the cache, then the project folder (when the project is known), then the flat folder, then a search of the
user's project folders. ``move_conversation_to_project`` moves it; handles are never held open, so a move is safe
on Windows.

"""

from __future__ import annotations

import logging
import os
import pathlib
import re
import shutil
import threading
from typing import Dict, Optional, Tuple

from config.settings import TRANSCRIPTS_DIR

logger = logging.getLogger(__name__)

_UNSAFE = re.compile(r"[^A-Za-z0-9._@+=-]")
_lock = threading.RLock()
_folders: Dict[Tuple[str, str], pathlib.Path] = {}      # (user, conversation) -> folder, only while it exists


def root() -> pathlib.Path:
    return pathlib.Path(TRANSCRIPTS_DIR)


def safe_name(value: object) -> str:
    """A value that is safe to use as one path component (never empty, never a traversal)."""
    text = _UNSAFE.sub("_", str(value or "").strip())
    if text in ("", ".", ".."):
        text = "_" + text.replace(".", "_")
    return text[:200]


def _user_root(user_id: str) -> pathlib.Path:
    return root() / safe_name(user_id)


def flat_conversation_folder(user_id: str, conversation_id: str) -> pathlib.Path:
    return _user_root(user_id) / "conversations" / safe_name(conversation_id)


def project_conversation_folder(user_id: str, project_id: str, conversation_id: str) -> pathlib.Path:
    return _user_root(user_id) / "projects" / safe_name(project_id) / "conversations" / safe_name(conversation_id)


def _find_in_projects(user_id: str, conversation_id: str) -> Optional[pathlib.Path]:
    projects = _user_root(user_id) / "projects"
    try:
        for entry in projects.iterdir():
            candidate = entry / "conversations" / safe_name(conversation_id)
            if candidate.is_dir():
                return candidate
    except OSError:
        pass
    return None


def conversation_folder(user_id: str, conversation_id: str, project_id: Optional[str] = None) -> pathlib.Path:
    """
    The folder of this conversation (not created). A conversation that has a project and a flat folder (it was
    linked after it started) is moved to the project folder here, so every caller sees one place.
    """
    key = (str(user_id), str(conversation_id))
    with _lock:
        cached = _folders.get(key)
        if cached is not None and cached.is_dir():
            if project_id and "projects" not in cached.parts:
                moved = _move_flat_to_project(user_id, conversation_id, project_id, cached)
                if moved is not None:
                    return moved
            return cached
        _folders.pop(key, None)

        flat = flat_conversation_folder(user_id, conversation_id)
        if project_id:
            wanted = project_conversation_folder(user_id, project_id, conversation_id)
            if wanted.is_dir():
                _folders[key] = wanted
                return wanted
            if flat.is_dir():
                moved = _move_flat_to_project(user_id, conversation_id, project_id, flat)
                if moved is not None:
                    return moved
            found = _find_in_projects(user_id, conversation_id)
            if found is not None:
                _folders[key] = found
                return found
            return wanted
        if flat.is_dir():
            _folders[key] = flat
            return flat
        found = _find_in_projects(user_id, conversation_id)
        if found is not None:
            _folders[key] = found
            return found
        return flat


def _move_flat_to_project(user_id: str, conversation_id: str, project_id: str,
                          current: pathlib.Path) -> Optional[pathlib.Path]:
    wanted = project_conversation_folder(user_id, project_id, conversation_id)
    if wanted.exists():
        return wanted
    try:
        from core.record.store import close_folder  # noqa: PLC0415 (store imports this module)
        close_folder(current)
        wanted.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(current), str(wanted))
    except OSError:
        logger.warning("Could not move the record of conversation %s into its project folder", conversation_id,
                       exc_info=True)
        return None
    _folders[(str(user_id), str(conversation_id))] = wanted
    return wanted


def move_conversation_to_project(user_id: str, conversation_id: str, project_id: str) -> Optional[pathlib.Path]:
    """Called when a conversation is linked to a project. Returns the new folder, or None if there is no record."""
    with _lock:
        _folders.pop((str(user_id), str(conversation_id)), None)
        found = conversation_folder(user_id, conversation_id)          # where it is now (no project given)
        if not found.is_dir():
            return None
        if "projects" in found.parts and safe_name(project_id) in found.parts:
            return found
        return _move_flat_to_project(user_id, conversation_id, project_id, found)


def daemon_run_folder(user_id: str, daemon_id: str, run_id: str) -> pathlib.Path:
    return _user_root(user_id) / "daemons" / safe_name(daemon_id) / "runs" / safe_name(run_id)


def lane_folder(parent: pathlib.Path, lane_id: str) -> pathlib.Path:
    return parent / "lanes" / safe_name(lane_id)


def delete_conversation(user_id: str, conversation_id: str) -> bool:
    """Remove the record of a conversation (every place it can be). True when something was removed."""
    from core.record.store import close_folder  # noqa: PLC0415
    removed = False
    with _lock:
        _folders.pop((str(user_id), str(conversation_id)), None)
        places = [flat_conversation_folder(user_id, conversation_id)]
        found = _find_in_projects(user_id, conversation_id)
        if found is not None:
            places.append(found)
        for place in places:
            if place.is_dir():
                close_folder(place)
                shutil.rmtree(place, ignore_errors=True)
                removed = removed or not place.exists()
    return removed


def release_conversation(user_id: str, conversation_id: str) -> None:
    """
    Let go of a chat's record without deleting it: close the files this process holds open (Windows will not move or remove a
    folder that has one open) and forget where the chat was. The cleaner calls it before it moves a chat to the trash.
    """
    from core.record.store import close_folder  # noqa: PLC0415
    with _lock:
        _folders.pop((str(user_id), str(conversation_id)), None)
        places = [flat_conversation_folder(user_id, conversation_id)]
        found = _find_in_projects(user_id, conversation_id)
        if found is not None:
            places.append(found)
        for place in places:
            if place.is_dir():
                close_folder(place)


def delete_daemon_runs(user_id: str, daemon_id: str) -> bool:
    """
    Remove the folder of a daemon's runs ({user}/daemons/{daemon}/), the record of every run it made. Called when the daemon is
    deleted: its runs are not kept (the cost goes to the permanent ledger first). True when the folder is gone.
    """
    from core.record.store import close_under  # noqa: PLC0415
    place = _user_root(user_id) / "daemons" / safe_name(daemon_id)
    with _lock:
        if not place.is_dir():
            return True
        close_under(place)
        shutil.rmtree(place, ignore_errors=True)
        return not place.exists()


def delete_all_conversations(user_id: str) -> None:
    """Remove the records of every conversation of a user (flat and in projects). Daemon runs are kept."""
    from core.record.store import close_under  # noqa: PLC0415
    with _lock:
        for key in [k for k in _folders if k[0] == str(user_id)]:
            _folders.pop(key, None)
        places = [_user_root(user_id) / "conversations"]
        try:
            places += [p / "conversations" for p in (_user_root(user_id) / "projects").iterdir()]
        except OSError:
            pass
        for place in places:
            if place.is_dir():
                close_under(place)
                shutil.rmtree(place, ignore_errors=True)


def forget_cache_for_tests() -> None:
    with _lock:
        _folders.clear()
