# core/security/risk/files.py
"""
S-12 completion: the file side of the risk gate.

The shell reader (shell_analysis.py) works on the text of a command and never touches the disk. Two things need the disk, and are
done here, by the gate and the dispatcher, not by the reader:

  * **Scripts a command runs.** ``python build.py`` or ``bash deploy.sh`` says nothing about what the file does. When the file exists
    it is read (a regular file, at most 100 KB, at most five per command; the text is only analysed, never run or sent anywhere) and
    judged as part of the command. A file that does not exist yet (written by the same command, or elsewhere) is not read, as before.
  * **Files a command downloaded.** After a shell command that downloads to a file (``curl -o x``, ``wget``, ``-OutFile``) the file's
    path is remembered for the conversation. A later command that names or runs that path counts as acting on content from outside EVA
    (``taint.DOWNLOADED``): one step riskier, like after reading a web page. The memory is in the process only and bounded, so a
    restart forgets it. (A download and a run in the same command are caught by the reader itself.)

Nothing here raises: a failure leaves the call judged on its own text, as before.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, Iterable, Optional

from core.security.risk import shell_analysis, taint

logger = logging.getLogger(__name__)

MAX_SCRIPT_BYTES = 100_000
MAX_SCRIPTS = 5


def normalize(path: str, cwd: str) -> str:
    """A path as an absolute, normalised, case-folded (on Windows) string, relative paths taken from ``cwd``."""
    p = os.path.expanduser(str(path).strip().strip("\"'"))
    if not os.path.isabs(p):
        p = os.path.join(cwd or "", p)
    return os.path.normcase(os.path.normpath(p))


def _looks_like_path(word: str) -> bool:
    return bool(word) and len(word) < 400 and any(c in word for c in ("/", "\\", "."))


async def shell_cwd(execution: Any, user_id: str, arguments: Optional[Dict[str, Any]]) -> str:
    """The folder a shell command of this conversation runs in (its session's folder, the project's, or the user's workspace)."""
    try:
        from core.shell.executor import ShellExecutor  # noqa: PLC0415
        from core.shell.session import ShellSession  # noqa: PLC0415
        conversation_id = getattr(execution, "conversation_id", None)
        session = await ShellSession.load(conversation_id) if conversation_id else None
        return ShellExecutor._resolve_cwd(
            explicit=(arguments or {}).get("cwd"), session_cwd=getattr(session, "cwd", "") or "", user_id=user_id,
            conversation_id=conversation_id, project_workspace=getattr(execution, "project_workspace", None))
    except Exception:  # noqa: BLE001
        try:
            from utils.workspace import get_user_workspace  # noqa: PLC0415
            return get_user_workspace(user_id)
        except Exception:  # noqa: BLE001
            return os.getcwd()


def _read(path: str) -> Optional[str]:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_SCRIPT_BYTES:
            return None
        with open(path, "rb") as fh:
            return fh.read(MAX_SCRIPT_BYTES).decode("utf-8", "replace")
    except OSError:
        return None


async def read_scripts(paths: Iterable[str], cwd: str) -> Dict[str, str]:
    """{path as written in the command: the file's text} for the scripts that exist and are small enough."""
    out: Dict[str, str] = {}
    for p in list(paths)[:MAX_SCRIPTS]:
        text = await asyncio.to_thread(_read, normalize(p, cwd))
        if text is not None:
            out[p] = text
    return out


async def prepare(execution: Any, user_id: str, command: Any, arguments: Optional[Dict[str, Any]]) -> tuple:
    """
    For a shell command about to be judged: (the scripts it runs that could be read, the extra untrusted origins).
    The origins hold ``taint.DOWNLOADED`` when the command names or runs a file an earlier command of this conversation downloaded.
    """
    try:
        info = shell_analysis.inspect_command(command)
        known = taint.downloaded_paths(getattr(execution, "conversation_id", None))
        if not info["scripts"] and not known:
            return {}, set()
        cwd = await shell_cwd(execution, user_id, arguments)
        scripts = await read_scripts(info["scripts"], cwd)
        touched = bool(known) and any(
            normalize(w, cwd) in known for w in list(info["words"]) + list(info["scripts"]) if _looks_like_path(w))
        return scripts, ({taint.DOWNLOADED} if touched else set())
    except Exception:  # noqa: BLE001
        logger.debug("Risk gate: could not read scripts / downloads for a command", exc_info=True)
        return {}, set()


async def record_downloads(execution: Any, user_id: str, command: Any, arguments: Optional[Dict[str, Any]]) -> None:
    """After a shell command ran: remember the files it downloaded (see the module docstring)."""
    try:
        if not command:
            return
        info = shell_analysis.inspect_command(command)
        if not info["downloads"]:
            return
        cwd = await shell_cwd(execution, user_id, arguments)
        taint.remember_downloads(getattr(execution, "conversation_id", None), {normalize(p, cwd) for p in info["downloads"]})
    except Exception:  # noqa: BLE001
        logger.debug("Risk gate: could not record a download", exc_info=True)
