# core/scratch.py
"""
Scratch space per owner of work (P-27, decisions of 2026-12-07).

A place for working material nobody keeps: downloads, raw data, experiments, intermediate files. Every owner of work has its own,
inside the folder its relative paths resolve to (the project's folder, else the chat's or the daemon's own folder), under
``.eva/scratch/``:

    .eva/scratch/chats/<chat>/                          a chat
    .eva/scratch/chats/<chat>/agents/<helper>/          a subagent or background helper of that chat (nested helpers nest further)
    .eva/scratch/daemons/<daemon>/runs/<run>/           one run of a daemon (model or script)

How it is told: a model gets one line in its prompt with the RELATIVE path (no full path, so no Windows user name goes to the
provider); a shell command, a background process and a script daemon get ``EVA_SCRATCH`` (the full path; it stays on the machine).

Lifetimes:
  * the model clears its own and its children's at any time (``scratch_clear``, no approval: EVA-owned throwaway space); a chat's goes
    to the trash, a daemon run's is deleted;
  * a chat's scratch nobody cleared goes to the trash ``SCRATCH_CHAT_DAYS`` after the chat's last message (core/tasks/cleanup.py);
  * a daemon run's is deleted when the run ends well; a failed run's is kept ``SCRATCH_FAILED_RUN_DAYS`` for debugging, then deleted;
  * deleting a chat or a daemon deletes its scratch; moving a chat into a project takes its scratch along.

The folder names are short (8 characters of the id), so a small model does not mistype a long one.

"""

from __future__ import annotations

import logging
import os
import pathlib
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

REL_ROOT = ".eva/scratch"
ENV_NAME = "EVA_SCRATCH"
TRASH_KIND = "scratch"
_SLUG = re.compile(r"[^a-z0-9]+")


# ---------------------------------------------------------------------------------------------------------------------
# where
# ---------------------------------------------------------------------------------------------------------------------

def slug(text: Any, length: int = 8) -> str:
    """A short, safe folder name from an id or a name: lower case letters and digits only."""
    s = _SLUG.sub("", str(text or "").lower())[:length]
    return s or "x"


def chat_rel(conversation_id: str) -> str:
    return f"{REL_ROOT}/chats/{slug(conversation_id)}"


def daemon_rel(daemon_id: str) -> str:
    return f"{REL_ROOT}/daemons/{slug(daemon_id)}"


def run_rel(daemon_id: str, execution_id: str) -> str:
    return f"{daemon_rel(daemon_id)}/runs/{slug(execution_id)}"


def helper_rel(parent_rel: str, agent_name: str, call_id: Optional[str]) -> str:
    """A helper's scratch, inside the scratch of whoever started it (one folder per delegation, so two calls to one agent never mix)."""
    return f"{parent_rel}/agents/{slug(agent_name, 24)}-{slug(call_id, 6)}"


def is_daemon_run(execution: Any) -> bool:
    return getattr(execution, "execution_mode", None) == "daemon"


def working_folder(user_id: str, conversation_id: Optional[str], project_workspace: Optional[str]) -> pathlib.Path:
    """The folder a run's relative paths resolve to (as utils.workspace.resolve_path_for_user resolves them)."""
    if project_workspace:
        return pathlib.Path(project_workspace)
    from utils.workspace import get_conversation_dir, get_user_workspace  # noqa: PLC0415
    if conversation_id:
        return pathlib.Path(get_conversation_dir(user_id, conversation_id))
    return pathlib.Path(get_user_workspace(user_id))


def base_rel(execution: Any) -> str:
    """The scratch of the run itself (not of a helper running inside it)."""
    if is_daemon_run(execution):
        return run_rel(getattr(execution, "conversation_id", "") or "daemon", getattr(execution, "execution_id", "") or "run")
    return chat_rel(getattr(execution, "conversation_id", "") or "chat")


def own_rel(execution: Any) -> str:
    """The scratch of whoever is acting now: a helper's own while a helper runs, else the run's."""
    return getattr(execution, "scratch_rel", None) or base_rel(execution)


def _text(value: Any) -> Optional[str]:
    """Only a real string is a path or an id (a stand-in object in a test once made folders named after itself)."""
    return value if isinstance(value, str) and value else None


def _folder(execution: Any) -> pathlib.Path:
    return working_folder(_text(getattr(execution, "user_id", None)) or "", _text(getattr(execution, "conversation_id", None)),
                          _text(getattr(execution, "project_workspace", None)))


def own_dir(execution: Any, *, make: bool = True) -> pathlib.Path:
    folder = _folder(execution)
    path = folder / own_rel(execution)
    if make:
        try:
            path.mkdir(parents=True, exist_ok=True)
            keep_out_of_git(folder)
        except OSError:
            logger.debug("Could not make the scratch folder %s", path, exc_info=True)
    return path


def keep_out_of_git(folder: pathlib.Path) -> None:
    """EVA's own ignore file inside ``.eva`` keeps ``scratch/`` out of git; the user's own ignore files are never touched."""
    ignore = folder / ".eva" / ".gitignore"
    try:
        ignore.parent.mkdir(parents=True, exist_ok=True)
        current = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
        if not any(line.strip() in ("scratch/", "scratch", "/scratch/") for line in current.splitlines()):
            nl = chr(10)
            ignore.write_text(current + ("" if not current or current.endswith(nl) else nl)
                              + "# EVA's scratch space (throwaway working files)" + nl + "scratch/" + nl, encoding="utf-8")
    except OSError:
        logger.debug("Could not write %s", ignore, exc_info=True)


def attach(execution: Any) -> Optional[str]:
    """At the start of a run: the run's scratch, made and set on it. Returns the relative path for the prompt, or None. Never raises."""
    try:
        if not _text(getattr(execution, "user_id", None)):
            return None                                     # no owner: nothing is made (never a folder for an empty user)
        rel = base_rel(execution)
        execution.scratch_rel = rel
        own_dir(execution)
        return rel
    except Exception:  # noqa: BLE001 -- a run without scratch still runs
        logger.debug("Could not attach a scratch folder", exc_info=True)
        return None


def process_root(execution: Any) -> Optional[str]:
    """
    P-29: the scratch folder of whoever starts a background process; the process gets its own folder inside it (``processes/<id>/``,
    made by the executor when it starts). None without a run or an owner: the process then logs where it always did.
    """
    try:
        if execution is None or not _text(getattr(execution, "user_id", None)):
            return None
        return str(own_dir(execution, make=False))
    except Exception:  # noqa: BLE001
        return None


def env_for(execution: Any) -> Dict[str, str]:
    """``EVA_SCRATCH`` for a command, a process or a script started by this run (the full path: it stays on this machine)."""
    try:
        if execution is None or not getattr(execution, "user_id", None):
            return {}
        # Not made here: this runs inside a tool call, where a new folder (and EVA's ignore file) would be counted as the command's own
        # change by the restore scan. The folder is made when the run or the helper starts (attach, delegate).
        return {ENV_NAME: str(own_dir(execution, make=False))}
    except Exception:  # noqa: BLE001
        return {}


def prompt_line(rel: Optional[str], *, daemon_run: bool = False) -> str:
    """The line a model gets: where its scratch is, what it is for, and that it does not last."""
    if not rel:
        return ""
    from config.settings import SCRATCH_CHAT_DAYS  # noqa: PLC0415
    lasts = ("it is deleted when this run ends" if daemon_run
             else f"what you leave is cleared {SCRATCH_CHAT_DAYS} days after the conversation's last message")
    return (f"- **Scratch folder:** `{rel}/` (in shell commands and scripts: the `{ENV_NAME}` environment variable) -- for downloads, "
            f"raw data, experiments and working notes you will not keep. Clear what you no longer need with `scratch_clear`; {lasts}. "
            "Anything the user should keep goes in the working folder, never here. To hand work over (to whoever asked you, a helper or "
            "the next step), write it here as a file (Markdown, JSON or CSV) and give its path and format instead of pasting it all.")


# ---------------------------------------------------------------------------------------------------------------------
# helpers that are still running (a parent may not clear a running child's scratch)
# ---------------------------------------------------------------------------------------------------------------------

_running: Set[str] = set()
_running_lock = threading.Lock()


def _key(path: pathlib.Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def helper_started(path: pathlib.Path) -> None:
    with _running_lock:
        _running.add(_key(path))


def helper_finished(path: pathlib.Path) -> None:
    with _running_lock:
        _running.discard(_key(path))


def _inside(path: pathlib.Path, folder: pathlib.Path) -> bool:
    p, f = _key(path), _key(folder)
    return p == f or p.startswith(f.rstrip(os.sep) + os.sep)


def _running_inside(target: pathlib.Path, own: pathlib.Path) -> Optional[str]:
    """A running helper whose scratch is the target, inside it, or around it (other than the caller's own), else None."""
    with _running_lock:
        busy = list(_running)
    for b in busy:
        bp = pathlib.Path(b)
        if _key(bp) == _key(own):
            continue
        if _inside(bp, target) or _inside(target, bp):
            return bp.name
    return None


# ---------------------------------------------------------------------------------------------------------------------
# clearing
# ---------------------------------------------------------------------------------------------------------------------

class ScratchError(Exception):
    pass


def _resolve_target(execution: Any, own: pathlib.Path, raw: str, children: Iterable[pathlib.Path] = ()) -> pathlib.Path:
    """A path the model gave: relative to its scratch (``data.csv``), or as it sees it (``.eva/scratch/chats/ab12cd34/data.csv``)."""
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        raise ScratchError("an empty path")
    if text.startswith(REL_ROOT + "/") or text == REL_ROOT:
        candidate = _folder(execution) / text
    elif os.path.isabs(text):
        candidate = pathlib.Path(text)
    else:
        candidate = own / text
    resolved = pathlib.Path(os.path.abspath(str(candidate)))
    if not _inside(resolved, own) and not any(_inside(resolved, c) for c in children):
        raise ScratchError("outside your scratch folder (you may clear only your own scratch, your helpers' and that of chats "
                           "started from your task cards)")
    return resolved


def _size(path: pathlib.Path) -> Tuple[int, int]:
    from core.storage import trash  # noqa: PLC0415
    try:
        return trash.measure(path)
    except OSError:
        return 0, 0


def clear(execution: Any, paths: Optional[Iterable[str]] = None, everything: bool = False,
          children: Iterable[Tuple[pathlib.Path, bool]] = (), processes: Iterable[pathlib.Path] = ()) -> Dict[str, Any]:
    """
    Clear part or all of the caller's scratch (its helpers' inside it included), or named parts of the scratch of chats started from
    its task cards (``children``: (folder, has a run going), from child_chats). A chat's goes to the trash (it can be put back); a
    daemon run's is deleted. A running helper's or child chat's scratch is never touched, nor the folder of a background process still
    running (``processes``: their folders, from running_process_dirs). Blocking: call it in a worker thread.
    """
    children = list(children)
    live_processes = list(processes)
    child_dirs = [c for c, _r in children]
    busy_children = [c for c, running in children if running]
    from core.storage import trash  # noqa: PLC0415
    own = own_dir(execution)
    targets: List[pathlib.Path] = []
    skipped: List[Dict[str, str]] = []
    if everything:
        targets = sorted(own.iterdir(), key=lambda p: p.name) if own.is_dir() else []
    else:
        for raw in paths or []:
            try:
                target = _resolve_target(execution, own, raw, child_dirs)
            except ScratchError as exc:
                skipped.append({"path": str(raw), "why": str(exc)})
                continue
            if _key(target) == _key(own):
                targets.extend(sorted(own.iterdir(), key=lambda p: p.name) if own.is_dir() else [])
            elif target.exists() or target.is_symlink():
                targets.append(target)
            else:
                skipped.append({"path": str(raw), "why": "not found (it may already be cleared)"})
    chosen: List[pathlib.Path] = []
    for t in dict.fromkeys(targets):                                       # unique, in order
        if any(_inside(t, c) for c in busy_children):
            skipped.append({"path": _rel_to(own, t), "why": "that chat has a run going; clear it when it has finished"})
            continue
        if any(_inside(p, t) or _inside(t, p) for p in live_processes):
            skipped.append({"path": _rel_to(own, t), "why": "a background process is still running there (its log is in it); stop it first"})
            continue
        busy = _running_inside(t, own)
        if busy:
            skipped.append({"path": _rel_to(own, t), "why": f"a helper is still running there ({busy}); clear it when it has finished"})
        else:
            chosen.append(t)
    if not chosen:
        return {"cleared": [], "skipped": skipped, "bytes": 0, "files": 0, "to_trash": False}
    size = files = 0
    for t in chosen:
        b, f = _size(t)
        size, files = size + b, files + f
    names = [_rel_to(own, t) for t in chosen]
    user_id = getattr(execution, "user_id", "")
    if is_daemon_run(execution) and not any(_inside(t, c) for t in chosen for c in child_dirs):
        for t in chosen:
            trash.remove_path(t)
        return {"cleared": names, "skipped": skipped, "bytes": size, "files": files, "to_trash": False}
    from core.storage.expiry import _trash_limits  # noqa: PLC0415
    largest, room = _trash_limits(user_id)
    if size > largest or size > room:
        skipped.extend({"path": n, "why": "too large for the trash, so it was left where it is (delete it with the shell if you are sure)"}
                       for n in names)
        return {"cleared": [], "skipped": skipped, "bytes": 0, "files": 0, "to_trash": False}
    try:
        trash.add(user_id, TRASH_KIND, "Scratch files", chosen, {"conversation_id": getattr(execution, "conversation_id", None),
                                                                  "reason": "cleared by the model"})
        trash.log(user_id, "trashed", TRASH_KIND, bytes=size, files=files, note="cleared by the model")
    except trash.TrashError as exc:
        skipped.extend({"path": n, "why": str(exc)} for n in names)
        return {"cleared": [], "skipped": skipped, "bytes": 0, "files": 0, "to_trash": False}
    return {"cleared": names, "skipped": skipped, "bytes": size, "files": files, "to_trash": True}


def _rel_to(own: pathlib.Path, path: pathlib.Path) -> str:
    try:
        return os.path.relpath(str(path), str(own)).replace("\\", "/")
    except ValueError:
        return path.name


# ---------------------------------------------------------------------------------------------------------------------
# a daemon run's end, a deletion, a move
# ---------------------------------------------------------------------------------------------------------------------

def finish_daemon_run(execution: Any, succeeded: bool) -> None:
    """A run that ended well leaves nothing behind; a failed run's scratch is kept for debugging (expiry deletes it later). Never raises."""
    if not succeeded:
        return
    try:
        from core.storage import trash  # noqa: PLC0415
        path = _folder(execution) / base_rel(execution)
        if path.exists():
            trash.remove_path(path)
    except Exception:  # noqa: BLE001
        logger.debug("Could not remove a daemon run's scratch", exc_info=True)


def remove_tree(path: pathlib.Path) -> int:
    """Delete a scratch folder outright (its owner is gone). Returns the bytes freed. Never raises."""
    try:
        from core.storage import trash  # noqa: PLC0415
        if not path.exists():
            return 0
        size, _files = _size(path)
        trash.remove_path(path)
        return size
    except Exception:  # noqa: BLE001
        logger.debug("Could not remove %s", path, exc_info=True)
        return 0


def chat_dir(user_id: str, conversation_id: str, project_folder: Optional[str]) -> pathlib.Path:
    """Where a chat's scratch is: in its project's folder, else in the chat's own folder (not made)."""
    if project_folder:
        return pathlib.Path(project_folder) / chat_rel(conversation_id)
    from utils.workspace import get_user_root  # noqa: PLC0415
    return get_user_root(user_id) / "conversations" / conversation_id / chat_rel(conversation_id)


def daemon_dir(user_id: str, daemon_id: str, project_folder: Optional[str]) -> pathlib.Path:
    if project_folder:
        return pathlib.Path(project_folder) / daemon_rel(daemon_id)
    from utils.workspace import get_user_root  # noqa: PLC0415
    return get_user_root(user_id) / "conversations" / daemon_id / daemon_rel(daemon_id)


def remove_chat(user_id: str, conversation_id: str, project_folder: Optional[str]) -> int:
    """A deleted chat's scratch goes with it (in a project's folder; the chat's own folder is deleted as a whole anyway)."""
    return remove_tree(chat_dir(user_id, conversation_id, project_folder))


def remove_daemon(user_id: str, daemon_id: str, project_folder: Optional[str]) -> int:
    """A deleted daemon's scratch (all its runs') goes with it."""
    return remove_tree(daemon_dir(user_id, daemon_id, project_folder))


def move_chat(user_id: str, conversation_id: str, old_project_folder: Optional[str], new_project_folder: Optional[str]) -> bool:
    """
    A chat moved into a project takes its scratch along (before the chat's files move: otherwise the chat's ``.eva`` folder would be
    kept with the chat's private folder and the scratch left behind). True when there was nothing to move or all of it moved.
    """
    from core.storage.chat_move import transfer  # noqa: PLC0415
    source = chat_dir(user_id, conversation_id, old_project_folder)
    if not source.exists():
        return True
    target = chat_dir(user_id, conversation_id, new_project_folder)
    if _key(source) == _key(target):
        return True
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():                                   # merge: each item, never overwriting
            ok = True
            for item in list(source.iterdir()):
                dest = target / item.name
                ok = (not dest.exists() and transfer(item, dest)) and ok
            if ok:
                source.rmdir()
            return ok
        return transfer(source, target)
    except OSError:
        logger.warning("Could not move a chat's scratch into its project: user=%s conv=%s", user_id, conversation_id, exc_info=True)
        return False


# ---------------------------------------------------------------------------------------------------------------------
# expiry (the daily cleanup pass)
# ---------------------------------------------------------------------------------------------------------------------

async def load_owners() -> Dict[str, Dict[str, Any]]:
    """Per user: the chats (last activity, project folder) and the daemons (project folder), and every project folder."""
    from sqlalchemy import select  # noqa: PLC0415

    from core.db.models import Conversation, DaemonConfig, Project  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    from core.storage.expiry import _epoch  # noqa: PLC0415
    from utils.workspace import get_user_root  # noqa: PLC0415

    out: Dict[str, Dict[str, Any]] = {}
    async with AsyncSessionLocal() as db:
        folders: Dict[str, str] = {}
        for pid, user_id, path in (await db.execute(select(Project.id, Project.user_id, Project.workspace_path))).all():
            folders[str(pid)] = path or str(get_user_root(str(user_id)) / "projects" / str(pid))
            out.setdefault(str(user_id), {"chats": {}, "daemons": {}, "projects": set()})["projects"].add(folders[str(pid)])
        for cid, user_id, pid, title, updated, created in (await db.execute(select(
                Conversation.id, Conversation.user_id, Conversation.project_id, Conversation.title, Conversation.updated_at,
                Conversation.created_at))).all():
            user = out.setdefault(str(user_id), {"chats": {}, "daemons": {}, "projects": set()})
            user["chats"][str(cid)] = {"last": max(_epoch(updated), _epoch(created)), "folder": folders.get(str(pid)) if pid else None,
                                       "title": title or "Untitled chat"}
        for did, user_id, pid in (await db.execute(select(DaemonConfig.id, DaemonConfig.user_id, DaemonConfig.project_id))).all():
            user = out.setdefault(str(user_id), {"chats": {}, "daemons": {}, "projects": set()})
            user["daemons"][str(did)] = {"folder": folders.get(str(pid)) if pid else None}
    return out


def _newest(path: pathlib.Path) -> float:
    newest = 0.0
    try:
        newest = path.stat().st_mtime
        for p in path.rglob("*"):
            try:
                newest = max(newest, p.stat().st_mtime)
            except OSError:
                pass
    except OSError:
        pass
    return newest


def expire_user(user_id: str, owners: Dict[str, Any], now: Optional[float] = None) -> Dict[str, int]:
    """
    One user's pass. Blocking: run it in a worker thread.
      * a chat's scratch, ``SCRATCH_CHAT_DAYS`` after the chat's last message: to the trash (too large for the trash: kept, as chat
        folders are);
      * a daemon run's scratch older than ``SCRATCH_FAILED_RUN_DAYS`` (a run that ended well left none): deleted;
      * scratch whose chat or daemon no longer exists: deleted.
    """
    from config.settings import SCRATCH_CHAT_DAYS, SCRATCH_FAILED_RUN_DAYS  # noqa: PLC0415
    from core.storage import cleaner, expiry  # noqa: PLC0415
    from utils.workspace import get_user_root  # noqa: PLC0415

    now = time.time() if now is None else now
    stats = {"chats_trashed": 0, "runs_removed": 0, "orphans_removed": 0, "kept": 0}
    chats, daemons = owners.get("chats", {}), owners.get("daemons", {})
    by_chat_slug = {slug(cid): (cid, info) for cid, info in chats.items()}
    by_daemon_slug = {slug(did): did for did in daemons}

    roots: List[pathlib.Path] = [pathlib.Path(p) / REL_ROOT for p in owners.get("projects", set())]
    conv_root = get_user_root(user_id) / "conversations"
    try:
        roots += [c / REL_ROOT for c in conv_root.iterdir() if c.is_dir()]
    except OSError:
        pass

    for root in roots:
        if not root.is_dir():
            continue
        for chat in _children(root / "chats"):
            hit = by_chat_slug.get(chat.name)
            if hit is None:                                   # the chat is gone: nothing can ask for these files again
                remove_tree(chat)
                stats["orphans_removed"] += 1
                continue
            cid, info = hit
            if cleaner.is_busy(cid) or info["last"] > now - SCRATCH_CHAT_DAYS * 86400:
                continue
            outcome = trash_expired(user_id, chat, cid, info.get("title") or "a chat", now)
            if outcome == "kept":
                stats["kept"] += 1
            else:
                stats["chats_trashed"] += 1
        for daemon in _children(root / "daemons"):
            if daemon.name in by_daemon_slug and cleaner.is_busy(by_daemon_slug[daemon.name]):
                continue
            if daemon.name not in by_daemon_slug:
                remove_tree(daemon)
                stats["orphans_removed"] += 1
                continue
            for run in _children(daemon / "runs"):
                if _newest(run) < now - SCRATCH_FAILED_RUN_DAYS * 86400:
                    remove_tree(run)
                    stats["runs_removed"] += 1
    return stats


def trash_expired(user_id: str, folder: pathlib.Path, conversation_id: str, title: str, now: Optional[float] = None) -> str:
    """
    A chat's expired scratch to the trash as kind ``scratch`` (so it can be put back into a project folder of the user's own too), titled
    after the chat. -> ``trashed`` | ``removed`` (it held no file) | ``kept`` (too large for the trash, or it could not move). Never raises.
    """
    from core.storage import trash  # noqa: PLC0415
    from core.storage.expiry import _trash_limits  # noqa: PLC0415
    try:
        size, files = trash.measure(folder)
        if not files:
            trash.remove_path(folder)
            return "removed"
        largest, room = _trash_limits(user_id)
        if size > largest or size > room:
            logger.warning("[CLEANUP] A chat's scratch is too large for the trash, so it was kept: user=%s folder=%s bytes=%d",
                           user_id, folder.name, size)
            return "kept"
        trash.add(user_id, TRASH_KIND, f"Scratch files of {title}", [folder], {"conversation_id": conversation_id, "reason": "expired"}, now)
        trash.log(user_id, "trashed", TRASH_KIND, bytes=size, files=files, note="expired", now=now)
        return "trashed"
    except (OSError, trash.TrashError):
        logger.warning("[CLEANUP] A chat's scratch could not be moved to the trash, so it was kept: user=%s", user_id, exc_info=True)
        return "kept"


def _children(folder: pathlib.Path) -> List[pathlib.Path]:
    try:
        return [c for c in folder.iterdir() if c.is_dir() and not c.is_symlink()]
    except OSError:
        return []


# ---------------------------------------------------------------------------------------------------------------------
# project folders (for the callers that delete or move)
# ---------------------------------------------------------------------------------------------------------------------

def project_folder(user_id: str, project_id: str, workspace_path: Optional[str]) -> str:
    """A project's folder: the one it was given, else EVA's own folder for it."""
    if workspace_path:
        return workspace_path
    from utils.workspace import get_user_root  # noqa: PLC0415
    return str(get_user_root(user_id) / "projects" / project_id)


async def project_folder_of(user_id: str, project_id: Optional[str]) -> Optional[str]:
    """The folder of a project of this user, or None (no project, or it is gone). Never raises."""
    if not project_id:
        return None
    try:
        from core.db.repository import ProjectRepo  # noqa: PLC0415
        from core.db.session import AsyncSessionLocal  # noqa: PLC0415
        async with AsyncSessionLocal() as db:
            project = await ProjectRepo.get(db, project_id=project_id, user_id=user_id)
        return project_folder(user_id, project_id, getattr(project, "workspace_path", None)) if project else None
    except Exception:  # noqa: BLE001
        logger.debug("Could not read a project's folder", exc_info=True)
        return None


async def project_folders_of(user_id: str) -> List[str]:
    """Every project folder of this user. Never raises."""
    try:
        from sqlalchemy import select  # noqa: PLC0415
        from core.db.models import Project  # noqa: PLC0415
        from core.db.session import AsyncSessionLocal  # noqa: PLC0415
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(Project.id, Project.workspace_path).where(Project.user_id == user_id))).all()
        return [project_folder(user_id, str(pid), path) for pid, path in rows]
    except Exception:  # noqa: BLE001
        logger.debug("Could not list a user's project folders", exc_info=True)
        return []


def remove_all_chats(project_folders: Iterable[str]) -> int:
    """Every chat of the user was deleted: the chats' scratch in each project folder goes too (a chat's own folder went whole)."""
    return sum(remove_tree(pathlib.Path(f) / REL_ROOT / "chats") for f in project_folders)


def is_scratch_dir(parent: str, name: str) -> bool:
    """``<parent>/<name>`` is a scratch root (``.eva/scratch``): left out of restore scans and fork copies (throwaway, can be large)."""
    return name == "scratch" and os.path.basename(os.path.normpath(parent)) == ".eva"


# ---------------------------------------------------------------------------------------------------------------------
# the read rule (P-27, part 2): own scratch read and write, children's read only, nothing else
# ---------------------------------------------------------------------------------------------------------------------

def in_scratch(path: Any) -> bool:
    """The path is somewhere under a ``.eva/scratch`` folder (or is one)."""
    parts = [p.lower() for p in pathlib.PurePath(os.path.abspath(str(path))).parts]
    return any(parts[i] == ".eva" and parts[i + 1] == "scratch" for i in range(len(parts) - 1))


async def child_chats(execution: Any) -> List[Tuple[pathlib.Path, bool]]:
    """
    The scratch folders of this chat's descendants: the chats started from its task cards (P-25: the chat that offered a card is the
    parent of the chat started from it), and theirs, all the way down (P-29: any ancestor reaches any descendant), each with whether
    that chat has a run going now. Empty for a daemon run. Never raises.
    """
    if is_daemon_run(execution) or not _text(getattr(execution, "conversation_id", None)):
        return []
    try:
        from core.children import family  # noqa: PLC0415
        user_id = getattr(execution, "user_id", "")
        nodes = await family(user_id, execution.conversation_id)
        folders: Dict[Optional[str], Optional[str]] = {}
        out: List[Tuple[pathlib.Path, bool]] = []
        for n in nodes.values():
            if n.project_id not in folders:
                folders[n.project_id] = await project_folder_of(user_id, n.project_id)
            out.append((chat_dir(user_id, n.id, folders[n.project_id]), await _has_run_going(n.id)))
        return out
    except Exception:  # noqa: BLE001
        logger.debug("Could not list a chat's child chats", exc_info=True)
        return []


async def running_process_dirs(user_id: str) -> List[pathlib.Path]:
    """P-29: the own scratch folders (``.../processes/<id>/``) of the user's background processes still running. Never raises."""
    try:
        from core.db.repository import ProcessRepo  # noqa: PLC0415
        from core.db.session import AsyncSessionLocal  # noqa: PLC0415
        async with AsyncSessionLocal() as db:
            rows = await ProcessRepo.list_running_for_user(db, user_id)
        out = []
        for r in rows:
            folder = pathlib.Path(str(r.log_path or "")).parent
            if folder.name == str(r.id) and folder.parent.name == "processes":
                out.append(folder)
        return out
    except Exception:  # noqa: BLE001
        logger.debug("Could not list the running processes' folders", exc_info=True)
        return []


async def _has_run_going(conversation_id: str) -> bool:
    try:
        from core.execution.redis_registry import redis_execution_registry  # noqa: PLC0415
        client = await redis_execution_registry.connect()
        current = await client.get(f"conversation:{conversation_id}")
        if not current:
            return False
        status = await client.hget(f"execution:{current}", "status")
        return status not in (None, "completed", "failed", "cancelled", "aborted")
    except Exception:  # noqa: BLE001
        return True                       # unknown: treat as running (never clear what may be in use)


async def access_denial(execution: Any, resolved: Any, *, write: bool, shown: str = "") -> Optional[str]:
    """
    Why a file tool may not use this scratch path, or None. A path outside every scratch folder is not this rule's business. A run
    reads and writes its own scratch (its helpers' sits inside it); it reads the scratch of chats started from its task cards; it
    never uses a parent's or a sibling's.
    """
    if execution is None or not in_scratch(resolved):
        return None
    target = pathlib.Path(os.path.abspath(str(resolved)))
    if _inside(target, own_dir(execution, make=False)):
        if not write and not target.exists():
            cleared = cleared_into_trash(getattr(execution, "user_id", ""), target)
            if cleared:
                return (f"'{shown or 'That file'}' was cleared from your scratch on {cleared} (it went to the trash; the user can "
                        "restore it). Do not look for it again: get it again if you still need it, or ask the user.")
        return None
    if not write:
        for child, _running in await child_chats(execution):
            if _inside(target, child):
                return None
    rel = own_rel(execution)
    where = ("holds the scratch folders of other runs" if _inside(own_dir(execution, make=False), target)   # an ancestor of your own,
             else "is in another run's scratch folder")                                                     # e.g. `.eva/scratch` (2026-12-09)
    return (f"'{shown or 'That path'}' {where}. You may use only your own (`{rel}/`)"
            + ("" if write else " and read the scratch of chats started from your task cards (and from theirs)") + ".")


def cleared_into_trash(user_id: str, path: pathlib.Path) -> Optional[str]:
    """When a scratch file is missing because it was cleared to the trash: the date it went (YYYY-MM-DD), else None. Never raises."""
    try:
        from datetime import datetime, timezone  # noqa: PLC0415
        from core.storage import trash  # noqa: PLC0415
        for entry in trash.list_entries(user_id):
            if entry.kind not in (TRASH_KIND, "chat_files"):
                continue
            for move in entry.moves:
                if _inside(path, pathlib.Path(move.get("original", ""))):
                    return datetime.fromtimestamp(entry.trashed_at, timezone.utc).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        logger.debug("Could not look in the trash", exc_info=True)
    return None
