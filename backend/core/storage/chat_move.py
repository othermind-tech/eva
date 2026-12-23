# core/storage/chat_move.py
"""
Moving a chat's files into a project (2026-12-03).

A chat started in a project writes into the project's folder, so a chat moved into one has its files put there too, whether that is
EVA's own folder for the project or a folder of the user's. What moves is what is in the chat's own folders: the standard one and any
private folder under ``projects/<id>/conversations/`` (where moves before this one put them).

Rules:

  * **Nothing is overwritten.** A name that is taken gets ``name (2)``. Folders of the same name are merged file by file, except a
    repository (it has ``.git``/``.hg``/``.svn``), which is never mixed with anything: the incoming folder is renamed.
  * **EVA's own files stay with the chat**, in its private folder under the new project: the old log, the redirect marker, and a
    repository or ``.eva`` folder at the top of the chat's folder (moving ``.git`` would turn the project into a repository).
  * **Another drive:** a file is copied, the copy is compared with the original, and only then is the original removed.
  * **Links are moved as links** (or left where they are), never entered.
  * **Restore points follow the files** (``repoint``), by each file's own new name. A path that no longer exists (the chat deleted the
    file earlier) is never pointed at a file of the project's own: a rewind must not overwrite or delete what the chat never made.

Files already merged into a project's folder by an earlier move stay there if the chat moves on: they are that project's files, and
may have been used since. Blocking disk work: callers run it in a worker thread.
"""

from __future__ import annotations

import hashlib
import logging
import os
import pathlib
import shutil
import tempfile
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

LINK = ".project_link"
REPOSITORY_MARKS = (".git", ".hg", ".svn")
KEEP_WITH_CHAT = frozenset({"conversation.jsonl", ".eva", *REPOSITORY_MARKS})           # at the top of a chat's folder
EVA_FOLDERS = frozenset({"files", "knowledge", "conversations", ".eva"})                # EVA's own, in its folder for a project
MAX_NAMES = 200                                                                          # names listed in the answer


class FolderNotReachable(Exception):
    """The project's folder cannot be written to (a drive that is not there, a folder that was removed)."""


@dataclass
class Result:
    flat: pathlib.Path
    private: pathlib.Path
    target: pathlib.Path
    managed: bool                                  # the target is EVA's own folder for the project
    files_moved: int = 0
    moved: List[str] = field(default_factory=list)
    renamed: List[Dict[str, str]] = field(default_factory=list)
    left: List[Dict[str, str]] = field(default_factory=list)
    pairs: List[Tuple[str, str, bool]] = field(default_factory=list)      # (old, new, moved as a whole)
    roots: List[str] = field(default_factory=list)                       # the folders the files came from


def _same(a: pathlib.Path, b: pathlib.Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _inside(path: pathlib.Path, folder: pathlib.Path) -> bool:
    p, f = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return p == f or p.startswith(f.rstrip(os.sep) + os.sep)


def _is_repository(folder: pathlib.Path) -> bool:
    return any((folder / mark).exists() for mark in REPOSITORY_MARKS)


def _free_name(folder: pathlib.Path, name: str, taken: Iterable[str] = ()) -> pathlib.Path:
    """``name`` in ``folder``, or ``name (2)``, ``name (3)``... when it is taken (on disk, or in ``taken``)."""
    reserved = {t.lower() for t in taken}
    stem, suffix = os.path.splitext(name)
    candidate, n = folder / name, 2
    while candidate.exists() or candidate.is_symlink() or candidate.name.lower() in reserved:
        candidate = folder / f"{stem} ({n}){suffix}"
        n += 1
    return candidate


def _count_files(path: pathlib.Path) -> int:
    from utils.workspace import _is_real_dir  # noqa: PLC0415
    if not _is_real_dir(path):
        return 1
    return sum(_count_files(child) for child in path.iterdir())


def _digest(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def transfer(source: pathlib.Path, destination: pathlib.Path) -> bool:
    """
    Move one file, folder or link to ``destination``, which does not exist. True when all of it moved. On one drive this is a rename;
    otherwise each file is copied, compared and only then removed. What cannot be moved stays where it is.
    """
    from utils.workspace import _is_real_dir  # noqa: PLC0415
    try:
        os.rename(source, destination)
        return True
    except OSError:
        pass
    if _is_real_dir(source):
        try:
            destination.mkdir(exist_ok=True)
        except OSError:
            return False
        complete = True
        for child in list(source.iterdir()):
            complete = transfer(child, destination / child.name) and complete
        if complete:
            try:
                source.rmdir()
            except OSError:
                return False
        return complete
    if source.is_symlink() or not source.is_file():        # a link that cannot be renamed (another drive): leave it
        return False
    try:
        shutil.copy2(source, destination)
        if _digest(source) != _digest(destination):
            raise OSError("the copy differs from the original")
    except OSError:
        logger.warning("Move to project: %s could not be copied; it stays where it is", source.name, exc_info=True)
        try:
            destination.unlink()
        except OSError:
            pass
        return False
    try:
        source.unlink()
    except OSError:
        return False                                        # in use: the copy is there and the original stays too
    return True


def _place(result: Result, item: pathlib.Path, folder: pathlib.Path, *, top: bool) -> None:
    """Put one item of the chat into ``folder`` (inside the project's folder)."""
    from utils.workspace import _is_real_dir  # noqa: PLC0415
    reserved = EVA_FOLDERS if (top and result.managed) else frozenset()
    wanted = folder / item.name
    if (_is_real_dir(item) and _is_real_dir(wanted) and item.name.lower() not in reserved
            and item.name.lower() not in KEEP_WITH_CHAT and not _is_repository(item) and not _is_repository(wanted)):
        result.pairs.append((str(item), str(wanted), False))          # for what was in it once and is not any more
        for child in list(item.iterdir()):
            _place(result, child, wanted, top=False)
        try:
            item.rmdir()
        except OSError:
            pass
        return
    destination = _free_name(folder, item.name, reserved)
    count = _count_files(item)
    complete = transfer(item, destination)
    if destination.exists() or destination.is_symlink():
        result.pairs.append((str(item), str(destination), True))
        shown = destination.relative_to(result.target).as_posix() + ("/" if _is_real_dir(destination) else "")
        result.files_moved += count if complete else _count_files(destination)
        result.moved.append(shown)
        if destination.name != item.name:
            result.renamed.append({"from": (destination.parent / item.name).relative_to(result.target).as_posix(), "to": shown})
    if not complete:
        result.left.append({"name": item.name, "why": "It could not be moved (it may be in use). It is still in the chat's old folder."})


def _keep_with_chat(result: Result, item: pathlib.Path) -> None:
    """EVA's own file, or a repository's own folder, goes to the chat's private folder under the new project."""
    if _same(item.parent, result.private):
        return
    result.private.mkdir(parents=True, exist_ok=True)
    destination = _free_name(result.private, item.name)
    transfer(item, destination)
    if destination.exists():
        result.pairs.append((str(item), str(destination), True))
        if item.name.lower() != "conversation.jsonl":
            result.left.append({"name": item.name, "why": "It was kept with the chat, not put in the project folder."})


def sources_of(user_id: str, conversation_id: str) -> List[pathlib.Path]:
    """The chat's own folders: private ones under projects (the one it is in now first), then the standard one."""
    from utils.workspace import _linked_project, _project_dirs_of, get_user_root  # noqa: PLC0415
    flat = get_user_root(user_id) / "conversations" / conversation_id
    current = _linked_project(flat)
    private = _project_dirs_of(user_id, conversation_id)
    private.sort(key=lambda p: (p.parent.parent.name != current, p.parent.parent.name))
    return private + ([flat] if flat.is_dir() else [])


def has_files_to_move(user_id: str, conversation_id: str) -> bool:
    from utils.workspace import _is_real_dir  # noqa: PLC0415
    for source in sources_of(user_id, conversation_id):
        for item in source.iterdir():
            if item.name != LINK and item.name.lower() not in KEEP_WITH_CHAT and (not _is_real_dir(item) or any(item.iterdir())):
                return True
    return False


def ensure_reachable(user_id: str, project_id: str, project_folder: Optional[str]) -> None:
    """Raise FolderNotReachable when files could not be written into the project's folder. EVA's own folder is simply made."""
    from utils.workspace import get_user_root  # noqa: PLC0415
    managed = get_user_root(user_id) / "projects" / project_id
    folder = pathlib.Path(project_folder) if project_folder else managed
    try:
        if _same(folder, managed):
            folder.mkdir(parents=True, exist_ok=True)
        if not folder.is_dir():
            raise FolderNotReachable()            # a folder of the user's is never made for them: the drive may be missing
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".eva-write-test-"):
            pass
    except OSError as exc:
        raise FolderNotReachable() from exc


def move(user_id: str, conversation_id: str, project_id: str, project_folder: Optional[str] = None) -> Result:
    """Move the chat's files into the project's folder and leave the redirect at the standard place."""
    import json  # noqa: PLC0415

    from utils.workspace import get_user_root  # noqa: PLC0415
    root = get_user_root(user_id)
    flat = root / "conversations" / conversation_id
    managed = root / "projects" / project_id
    target = pathlib.Path(project_folder) if project_folder else managed
    result = Result(flat, managed / "conversations" / conversation_id, target, _same(target, managed))
    if result.managed:
        target.mkdir(parents=True, exist_ok=True)
    # A folder of the user's is never made here. With files to move the caller has already refused an unreachable one; with none,
    # the chat still joins the project and nothing is put anywhere.
    reachable = target.is_dir()

    for source in sources_of(user_id, conversation_id):
        if _inside(target, source):                       # a project folder inside the chat's own folder: nothing to move out of it
            result.left.append({"name": source.name, "why": "The project's folder is inside the chat's folder."})
            continue
        result.roots.append(str(source))
        for item in list(source.iterdir()):
            if item.name == LINK:
                continue
            if item.name.lower() in KEEP_WITH_CHAT:
                _keep_with_chat(result, item)
            elif reachable:
                _place(result, item, target, top=True)
        if not (_same(source, flat) or _same(source, result.private)):
            try:
                source.rmdir()
            except OSError:
                pass

    result.private.mkdir(parents=True, exist_ok=True)
    flat.mkdir(parents=True, exist_ok=True)
    (flat / LINK).write_text(json.dumps({"project_id": project_id}), encoding="utf-8")
    return result


def repoint(result: Result) -> Callable[[str], Optional[str]]:
    """
    For the restore points: where a saved path is now. None = leave it as it is (still there, or never in the chat's folders).
    Call after the move. The same path always gets the same answer.
    """
    key = lambda p: os.path.normcase(os.path.abspath(p))  # noqa: E731
    entries = [(key(old), new, whole) for old, new, whole in result.pairs] + [(key(r), str(result.target), False) for r in result.roots]
    answers: Dict[str, Optional[str]] = {}
    claimed: set = set()

    def resolve(path: str) -> Optional[str]:
        full = os.path.abspath(path)
        k = os.path.normcase(full)
        if k in answers:
            return answers[k]
        answer: Optional[str] = None
        matches = [e for e in entries if k == e[0] or k.startswith(e[0] + os.sep)]
        if matches and not os.path.lexists(full):
            old, new, whole = max(matches, key=lambda e: len(e[0]))
            rest = full[len(old):]
            answer = new + rest
            if not whole:                                    # it is not there to be moved: say where it would have gone
                parts = [p for p in rest.split(os.sep) if p]
                from_root = old in {key(r) for r in result.roots}
                if from_root and parts and parts[0].lower() in KEEP_WITH_CHAT:
                    answer = str(result.private) + rest
                elif from_root and parts and result.managed and parts[0].lower() in EVA_FOLDERS:
                    answer = os.path.join(new, f"{parts[0]} (2)", *parts[1:])
                stem, suffix = os.path.splitext(answer)
                n = 2
                while os.path.lexists(answer) or os.path.normcase(answer) in claimed:      # never the project's own file
                    answer = f"{stem} ({n}){suffix}"
                    n += 1
            claimed.add(os.path.normcase(answer))
        answers[k] = answer
        return answer

    return resolve
