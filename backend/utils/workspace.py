import json as _json
import os
import pathlib
import shutil
import stat
import time
from typing import Dict, Iterable, List, Optional

from config.settings import WORKSPACE_ROOT


# ---------------------------------------------------------------------------
# Root helpers
# ---------------------------------------------------------------------------

def get_user_root(user_id: str) -> pathlib.Path:
    """
    ~/eva_workspace/{user_id}/ — root of all user-owned data.
    Creates the directory on first call.
    """
    root = pathlib.Path(WORKSPACE_ROOT) / str(user_id)
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# Sub-directories
# ---------------------------------------------------------------------------

def get_user_workspace(user_id: str) -> str:
    """
    ~/eva_workspace/{user_id}/workspace/ — free-form file sandbox.
    Default CWD for shell execution and file tools.
    Returns a string (matches original API).
    """
    ws = get_user_root(user_id) / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return str(ws)


def get_user_projects_root(user_id: str) -> pathlib.Path:
    """~/eva_workspace/{user_id}/projects/ — parent of all project dirs."""
    p = get_user_root(user_id) / "projects"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_conversation_dir(
    user_id: str,
    conversation_id: str,
    project_id: Optional[str] = None,
) -> pathlib.Path:
    """
    Return the conversation's working directory.

    When ``project_id`` is explicitly provided the project-scoped path is used:
        ~/eva_workspace/{user_id}/projects/{project_id}/conversations/{conversation_id}/

    Otherwise the standard path is used:
        ~/eva_workspace/{user_id}/conversations/{conversation_id}/

    If the conversation was previously promoted via
    ``move_conversation_workspace_to_project()``, a ``.project_link`` redirect
    file is present at the standard location.  This function reads it and
    automatically returns the project-scoped path so that all callers (journal,
    shell executor, git tool) transparently resolve the correct directory after
    promotion without needing to be updated individually.
    """
    if project_id:
        p = get_user_root(user_id) / "projects" / project_id / "conversations" / conversation_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    # Check for a promotion redirect at the standard location
    standard = get_user_root(user_id) / "conversations" / conversation_id
    link_file = standard / ".project_link"
    if standard.exists() and link_file.exists():
        try:
            data = _json.loads(link_file.read_text(encoding="utf-8"))
            pid = data.get("project_id")
            if pid:
                p = get_user_root(user_id) / "projects" / pid / "conversations" / conversation_id
                p.mkdir(parents=True, exist_ok=True)
                return p
        except Exception:
            pass  # corrupt redirect — fall through to standard path

    standard.mkdir(parents=True, exist_ok=True)
    return standard


def get_project_dir(user_id: str, project_id: str) -> pathlib.Path:
    """~/eva_workspace/{user_id}/projects/{project_id}/"""
    p = get_user_projects_root(user_id) / project_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_project_knowledge_dir(user_id: str, project_id: str) -> pathlib.Path:
    """
    ~/eva_workspace/{user_id}/projects/{project_id}/knowledge/

    Stores RAG-indexed document blobs uploaded via POST /projects/{id}/knowledge.
    Kept separate from files/ (workspace blobs) so the two are never conflated.
    """
    p = get_project_dir(user_id, project_id) / "knowledge"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_user_rag_dir(user_id: str) -> pathlib.Path:
    """~/eva_workspace/{user_id}/rag/ — RAG document blobs."""
    p = get_user_root(user_id) / "rag"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_user_memory_dir(user_id: str) -> pathlib.Path:
    """~/eva_workspace/{user_id}/memory/ — user fact summaries."""
    p = get_user_root(user_id) / "memory"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_user_skills_dir(user_id: str) -> pathlib.Path:
    """~/eva_workspace/{user_id}/skills/ — user's personal skill library."""
    p = get_user_root(user_id) / "skills"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_user_scripts_dir(user_id: str) -> pathlib.Path:
    """~/eva_workspace/{user_id}/daemon_scripts/ -- scripts that script-mode daemons run (P-05a).

    The folder name is deliberately unusual: it is on the protected-path list (core/security/protected_paths.py), and a project
    may well have a folder called "scripts"."""
    p = get_user_root(user_id) / "daemon_scripts"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_user_hooks_dir(user_id: str) -> pathlib.Path:
    """~/eva_workspace/{user_id}/hooks/ — user-uploaded hook scripts (B-064)."""
    p = get_user_root(user_id) / "hooks"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_user_files_dir(user_id: str, project_id: Optional[str] = None) -> pathlib.Path:
    """
    Raw file/image library — non-RAG attachments (B-066).

    When project_id is set, files are scoped to the project workspace:
        ~/eva_workspace/{user_id}/projects/{project_id}/files/

    Otherwise falls back to the user-global library:
        ~/eva_workspace/{user_id}/files/
    """
    if project_id:
        p = get_project_dir(user_id, project_id) / "files"
    else:
        p = get_user_root(user_id) / "files"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------------------
# Workspace lifecycle helpers (B-075)
# ---------------------------------------------------------------------------

def find_stale_conversation_dirs(user_id: str, ttl_days: int, *, activity: Optional[Dict[str, float]] = None,
                                 keep: Iterable[str] = ()) -> List[str]:
    """
    The conversation IDs whose working folder has had no activity for ``ttl_days`` and may be expired by the daily cleanup.

    "Activity" is the later of the newest file in the folder and ``activity[id]`` (epoch seconds: the chat's last message, or a
    daemon's last run), so a chat in use keeps its older files. Never listed: an id in ``keep`` (what belongs to a project) and a
    folder with a ``.project_link`` (a chat moved into a project: its files are under the project).

    Only considers ~/eva_workspace/{user_id}/conversations/{conv_id}/ subdirs.
    Never touches workspace/, projects/, rag/, memory/, skills/, or hooks/.
    """
    conv_root = get_user_root(user_id) / "conversations"
    if not conv_root.exists():
        return []

    cutoff = time.time() - (ttl_days * 86400)
    keep = set(keep)
    stale: List[str] = []

    for entry in conv_root.iterdir():
        if not entry.is_dir() or entry.name in keep or (entry / ".project_link").exists():
            continue
        # Scan for the most-recent file mtime inside the dir
        latest_mtime = 0.0
        for p in entry.rglob("*"):
            if p.is_file():
                try:
                    latest_mtime = max(latest_mtime, p.stat().st_mtime)
                except OSError:
                    pass
        # Fall back to the directory's own mtime when it contains no files
        if latest_mtime == 0.0:
            try:
                latest_mtime = entry.stat().st_mtime
            except OSError:
                continue
        if max(latest_mtime, (activity or {}).get(entry.name, 0.0)) < cutoff:
            stale.append(entry.name)

    return stale


def _is_real_dir(path: pathlib.Path) -> bool:
    """A folder of its own: not a symlink and not a Windows junction (going into one would act on whatever it points at)."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    reparse_point = 0x400       # FILE_ATTRIBUTE_REPARSE_POINT: Python 3.11 reports a junction as a plain folder
    return stat.S_ISDIR(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & reparse_point)


def _project_dirs_of(user_id: str, conversation_id: str) -> List[pathlib.Path]:
    """Every folder this conversation has under a project (normally one; more were left by moves before 2026-12-03)."""
    projects = get_user_root(user_id) / "projects"
    try:
        candidates = [p / "conversations" / conversation_id for p in projects.iterdir() if p.is_dir()]
    except OSError:
        return []
    return [c for c in candidates if _is_real_dir(c)]


def _linked_project(standard: pathlib.Path) -> Optional[str]:
    try:
        return _json.loads((standard / ".project_link").read_text(encoding="utf-8")).get("project_id") or None
    except Exception:  # noqa: BLE001 -- no redirect, or one that cannot be read
        return None


def delete_conversation_workspace(user_id: str, conversation_id: str) -> int:
    """
    Delete every working folder of a single conversation: the standard one and any under a project.

    Returns the number of bytes freed (0 if no directories existed).
    Uses ignore_errors=True — a partial delete is acceptable.
    """
    if not conversation_id or conversation_id in (".", "..") or os.path.basename(conversation_id) != conversation_id:
        return 0                                                    # never let an odd id widen what is deleted
    standard = get_user_root(user_id) / "conversations" / conversation_id
    freed = 0
    for folder in [*_project_dirs_of(user_id, conversation_id), standard]:
        if not folder.exists():
            continue
        freed += sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and p.name != ".project_link")
        shutil.rmtree(folder, ignore_errors=True)
    return freed


def move_conversation_workspace_to_project(
    user_id: str,
    conversation_id: str,
    project_id: str,
    project_folder: Optional[str] = None,
) -> Dict[str, object]:
    """
    Move the conversation's files into the project's folder (``project_folder``; EVA's own folder for the project when None), where a
    chat started in the project writes, from wherever they are now. The rules (nothing overwritten, EVA's own files kept with the
    chat, another drive, links) are in core/storage/chat_move.py. A ``.project_link`` redirect stays at the standard location.

    Returns a dict with keys:
        moved        — True (always; idempotent)
        files_moved  — number of files put into the project's folder
        old_path     — absolute string of the standard conversations/ dir
        new_path     — the chat's private folder under the project (what get_conversation_dir() now returns)
        target       — the project's folder the files went into
        moved_names, renamed, left — what to tell the user (names relative to the project's folder)
        repoint      — for the restore points: saved path -> where it is now, or None
    """
    from core.storage import chat_move  # noqa: PLC0415
    done = chat_move.move(user_id, conversation_id, project_id, project_folder)
    return {
        "moved": True,
        "files_moved": done.files_moved,
        "old_path": str(done.flat),
        "new_path": str(done.private),
        "target": str(done.target),
        "moved_names": done.moved[:chat_move.MAX_NAMES],
        "renamed": done.renamed[:chat_move.MAX_NAMES],
        "left": done.left[:chat_move.MAX_NAMES],
        "repoint": chat_move.repoint(done),
    }


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------

def resolve_path_for_user(
    user_id: str,
    path: str,
    conversation_id: Optional[str] = None,
    project_workspace: Optional[str] = None,
) -> str:
    """
    Convert a relative path into an absolute path.

    Resolution order for relative paths:
      1. project_workspace (active project root) — when a project is active
      2. conversation_id dir — conversation-scoped scratch space
      3. user workspace root — legacy fallback

    Absolute paths are returned as-is.
    """
    if os.path.isabs(path):
        return path
    if project_workspace:
        return os.path.join(project_workspace, path)
    if conversation_id:
        base = str(get_conversation_dir(user_id, conversation_id))
    else:
        base = get_user_workspace(user_id)
    return os.path.join(base, path)


def is_path_in_workspace(
    user_id: str,
    path: str,
    conversation_id: Optional[str] = None,
    project_workspace: Optional[str] = None,
) -> bool:
    """
    True if `path`, resolved exactly as resolve_path_for_user() would resolve
    it, falls inside the applicable workspace root for this call (same
    3-tier priority: project_workspace > conversation dir > user workspace
    root). Handles absolute paths correctly too -- an absolute path that
    happens to land inside the root still counts as "in workspace".

    Used by core/tools/dispatcher.py's out-of-workspace approval gate
    (2026-08-18, B2-1.1):
    MUTATING/DESTRUCTIVE file-tool calls targeting a path outside this
    boundary get gated for human approval regardless of tool_approval_mode.

    Deliberately does not restrict what resolve_path_for_user() itself is
    allowed to resolve to -- EVA is meant to manage files anywhere on the
    user's machine, not just a sandboxed workspace, by design. This
    function only classifies in/out for the approval gate to act on.

    Fails closed: any resolution error (permission issue, malformed path,
    etc.) returns False ("outside") so an ambiguous path never silently
    skips the gate.
    """
    try:
        resolved = pathlib.Path(
            resolve_path_for_user(user_id, path, conversation_id, project_workspace)
        ).resolve()
    except Exception:
        return False

    if project_workspace:
        root = project_workspace
    elif conversation_id:
        root = str(get_conversation_dir(user_id, conversation_id))
    else:
        root = get_user_workspace(user_id)

    try:
        root_resolved = pathlib.Path(root).resolve()
        return resolved.is_relative_to(root_resolved)
    except Exception:
        return False
