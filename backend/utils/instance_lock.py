# utils/instance_lock.py
"""
One backend per data folder (2026-12-06).

A second backend on the same data folder ran its startup recovery before it found its port taken: it recorded the first one's
running work, and runs waiting for an approval, as aborted, and removed their markers (reproduced on the installed app's backend).
A backend that is not the one that serves (a windowless run, a developer's second server) would do the same, or run the same
daemons beside the first.

So every backend takes this lock first, before it touches anything. The lock is an operating-system lock on a file in the data folder:

  * the OS releases it when the process ends, however it ends, so a crash cannot leave it stuck;
  * the file handle is not inherited, so a process the backend started (a background process that outlives it) cannot hold it;
  * a backend that is still closing is waited for a few seconds (an update starts the new one while the old one finishes).

Standard library only, and no import of the app: the packaged entry point calls this before it loads anything heavy, so a refused
start takes a moment, not the time the app takes to load.
"""

from __future__ import annotations

import atexit
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import unquote, urlparse

EXIT_ALREADY_RUNNING = 73            # the exit code of a backend that found another one; the desktop app can say why
LOCK_NAME = "eva.lock"
INFO_NAME = "eva.lock.json"
DEFAULT_WAIT_SECONDS = 10.0

_held: Dict[str, "InstanceLock"] = {}        # lock path -> the one this process holds (the same process may take it again)


class AlreadyRunning(Exception):
    """Another backend holds this data folder. ``holder`` is what it wrote about itself (pid, started), when readable."""

    def __init__(self, directory: Path, holder: Optional[Dict[str, Any]] = None):
        self.directory, self.holder = directory, holder or {}
        who = f" (process {self.holder['pid']}, started {self.holder['started']})" if self.holder.get("pid") else ""
        super().__init__(f"EVA is already running{who}. Only one EVA can use the data folder {directory}.")


def data_directory(url: Optional[str] = None) -> Path:
    """
    The folder of the database (what a second backend would damage); else EVA_CONFIG_DIR; else the backend's own folder.
    ``url`` is the database address the application finally uses (eva.env may set it after the entry point has looked at the
    environment); by default it is read from the environment.
    """
    url = url or os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///./eva.db")
    if url.startswith("sqlite"):
        raw = unquote(urlparse(url).path) if "://" in url else ""
        if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":        # sqlite:///C:/x/eva.db -> C:/x/eva.db
            raw = raw[1:]
        if raw.startswith("//"):                                         # sqlite:////abs/path -> /abs/path
            raw = raw[1:]
        elif raw.startswith("/") and not os.path.isabs(raw[1:] or "x"):   # sqlite:///./eva.db -> ./eva.db
            raw = raw[1:]
        if raw and raw != ":memory:":
            return Path(raw).resolve().parent
    config = os.environ.get("EVA_CONFIG_DIR")
    return Path(config).resolve() if config else Path(__file__).resolve().parent.parent


class InstanceLock:
    def __init__(self, directory: Path, fd: int):
        self.directory, self._fd, self._count = directory, fd, 1

    # -- the OS lock -------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _try(fd: int) -> bool:
        try:
            if os.name == "nt":
                import msvcrt  # noqa: PLC0415
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl  # noqa: PLC0415
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def release(self) -> None:
        self._count -= 1
        if self._count > 0:
            return
        _held.pop(str(self.directory / LOCK_NAME), None)
        try:
            (self.directory / INFO_NAME).unlink()
        except OSError:
            pass
        try:
            if os.name == "nt":
                import msvcrt  # noqa: PLC0415
                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            os.close(self._fd)                   # closing releases a POSIX lock too
        except OSError:
            pass


def _read_holder(directory: Path) -> Dict[str, Any]:
    try:
        return json.loads((directory / INFO_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _forget_note(directory: Path, pid: int) -> None:
    """At the end of the process: remove the note if it is still ours (the entry point holds the lock until the process ends)."""
    if _read_holder(directory).get("pid") == pid:
        try:
            (directory / INFO_NAME).unlink()
        except OSError:
            pass


def acquire(directory: Optional[Path] = None, wait_seconds: Optional[float] = None) -> InstanceLock:
    """
    Take the lock of ``directory`` (the data folder by default), waiting up to ``wait_seconds`` (EVA_INSTANCE_LOCK_WAIT_SECONDS, 10)
    for a backend that is closing. Raises AlreadyRunning. The same process may take it again (tests, a lifespan inside a lifespan):
    each ``acquire`` is then paired with a ``release``.
    """
    directory = Path(directory) if directory is not None else data_directory()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / LOCK_NAME
    if str(path) in _held:
        _held[str(path)]._count += 1
        return _held[str(path)]
    if wait_seconds is None:
        try:
            wait_seconds = float(os.environ.get("EVA_INSTANCE_LOCK_WAIT_SECONDS", DEFAULT_WAIT_SECONDS))
        except ValueError:
            wait_seconds = DEFAULT_WAIT_SECONDS
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT)            # not inheritable (PEP 446): what the backend starts cannot hold it
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    while not InstanceLock._try(fd):
        if time.monotonic() >= deadline:
            os.close(fd)
            raise AlreadyRunning(directory, _read_holder(directory))
        time.sleep(0.25)
    lock = InstanceLock(directory, fd)
    _held[str(path)] = lock
    try:
        (directory / INFO_NAME).write_text(json.dumps({
            "pid": os.getpid(), "started": time.strftime("%Y-%m-%d %H:%M:%S"), "executable": sys.executable,
        }), encoding="utf-8")
    except OSError:
        pass                                                      # only a hint for the message of the one that is refused
    atexit.register(_forget_note, directory, os.getpid())
    return lock


def acquire_or_exit() -> InstanceLock:
    """For an entry point: take the lock, or say why on stderr and exit with EXIT_ALREADY_RUNNING, touching nothing."""
    try:
        return acquire()
    except AlreadyRunning as exc:
        print(str(exc), file=sys.stderr, flush=True)
        sys.exit(EXIT_ALREADY_RUNNING)
