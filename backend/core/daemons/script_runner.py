# core/daemons/script_runner.py
"""
Runs the saved script of a script-mode daemon (P-05a). No model is involved.

How a script is run
-------------------
* As a separate OS process, never in EVA's own process. (Other workflow tools that run user code in-process behind a "sandbox"
  have had repeated escapes; a process with a trimmed environment, a time limit and a killable tree is a smaller promise that EVA
  can keep.) The script runs as the user, like a hook script or a shell command.
* The interpreter comes from the file's extension: .py (Python), .ps1 (PowerShell), .bat / .cmd (Windows), .sh (bash).
* The environment is EVA's ``child_environment()``: without EVA's own secrets and the provider keys it manages.
* The run's facts arrive as JSON on stdin (daemon, run id, trigger text, workspace, project) and as ``EVA_*`` variables.
* The working folder is the project's folder for a project daemon, else the daemon's own folder.
* At most ``SCRIPT_TIMEOUT_SECONDS``; a user cancel stops it at once; the whole process tree is killed either way.
* Output is read as it comes and kept up to ``SCRIPT_MAX_OUTPUT_BYTES`` per stream; the rest is read and dropped, so a script that
  prints without end cannot fill memory. What was printed before a timeout or a cancel is kept.

How an outcome is classified
----------------------------
Exit 0 is success. Exit ``SCRIPT_RETRY_EXIT_CODE`` (75, EX_TEMPFAIL) means "failed for now, try again" and is a transient failure.
A timeout is transient. Any other exit code, a script that cannot be started, and a missing interpreter are permanent failures.
A deterministic script that fails the same way every time is not retried as if it were a network blip.
"""

from __future__ import annotations

import asyncio
import json
import locale
import logging
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from config.settings import SCRIPT_MAX_OUTPUT_BYTES, SCRIPT_RETRY_EXIT_CODE, SCRIPT_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

_POLL_SECONDS = 0.25
_KILL_GRACE_SECONDS = 3.0
# After the process has exited, how long its output pipes may stay open (a child it started can hold them) before we stop waiting.
_PIPE_GRACE_SECONDS = 2.0
_IS_WINDOWS = platform.system() == "Windows"
_INTERPRETER_NAME = {".py": "Python", ".ps1": "PowerShell", ".bat": "Windows (cmd)", ".cmd": "Windows (cmd)", ".sh": "bash"}


@dataclass
class ScriptResult:
    outcome: str = "exited"          # exited | timeout | cancelled | not_started
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    error: str = ""                  # why it was not started, or how it ended abnormally
    duration_ms: int = 0
    truncated: bool = False
    command: List[str] = field(default_factory=list)


def _which(*names: str) -> Optional[str]:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Finding an interpreter that works (B-109, 2026-12-06)
#
# A name on the PATH is not an interpreter. On Windows `python3` is often the Microsoft Store shortcut in WindowsApps: it exists,
# but without a Store Python it only prints "Python was not found" and exits 9009, so a script daemon failed for good on a machine
# that had a working `python` (found live on the packaged build). A packaged backend has no Python of its own to hand a script
# (sys.executable is the backend), so it asks the machine, and checks the answer: every candidate on the PATH is run once with a
# trivial command and the first that really works is used. The result is kept until the PATH changes; a failure is looked at again
# after a minute, so installing Python is noticed. (EVA picks by the file's
# extension, so it must pick carefully and say clearly when it cannot.)
# ---------------------------------------------------------------------------------------------------------------------

_PROBE_SECONDS = 8.0
_RECHECK_FAILED_SECONDS = 60.0
_MIN_PYTHON = (3, 8)
_PROBE_PY = "import sys; sys.stdout.write('%d.%d' % sys.version_info[:2])"
_probed: Dict[Tuple[str, str, str], Tuple[Optional[List[str]], str, float]] = {}      # (kind, override, PATH) -> (prefix, why not, when)


def _on_path(name: str) -> List[str]:
    """Every file called ``name`` on the PATH, in order (shutil.which gives only the first, which may be a stub in front of the real one)."""
    exts = [""]
    if _IS_WINDOWS:
        exts = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
        if pathlib.PurePath(name).suffix.lower() in [e.lower() for e in exts]:
            exts = [""]
    found: List[str] = []
    seen = set()
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder:
            continue
        for ext in exts:
            candidate = os.path.join(folder, name + ext)
            key = os.path.normcase(candidate)
            if key in seen or not os.path.isfile(candidate):
                continue
            if not _IS_WINDOWS and not os.access(candidate, os.X_OK):
                continue
            seen.add(key)
            found.append(candidate)
    return found


def _runs(prefix: List[str], args: List[str]) -> Optional[str]:
    """Run ``prefix + args`` once; its output when it exits 0 within the time limit, else None. Never raises."""
    try:
        done = subprocess.run(
            [*prefix, *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=_PROBE_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None


def _is_python(prefix: List[str]) -> bool:
    out = (_runs(prefix, ["-c", _PROBE_PY]) or "").strip()
    match = re.fullmatch(r"(\d+)\.(\d+)", out)
    return bool(match) and (int(match.group(1)), int(match.group(2))) >= _MIN_PYTHON


def _is_bash(prefix: List[str]) -> bool:
    return "eva-ok" in (_runs(prefix, ["-c", "echo eva-ok"]) or "")


def _search(kind: str, override: str) -> Tuple[Optional[List[str]], str]:
    """(command prefix, why not). ``why not`` is empty when one was found."""
    check = _is_python if kind == "python" else _is_bash
    if override:                                                  # an explicit choice is used or refused, never replaced
        if check([override]):
            return [override], ""
        return None, f"EVA_SCRIPT_PYTHON is set to '{override}', which did not run {'Python ' + '.'.join(map(str, _MIN_PYTHON)) + ' or newer' if kind == 'python' else 'bash'}."
    tried: List[str] = []
    candidates = ([([p], p) for n in ("python3", "python") for p in _on_path(n)] + [([p, "-3"], p) for p in _on_path("py")]
                  if kind == "python" else [([p], p) for n in ("bash", "sh") for p in _on_path(n)])
    for prefix, shown in candidates:
        if check(prefix):
            return prefix, ""
        tried.append(shown)
    if not tried:
        return None, f"No {'python3, python or py' if kind == 'python' else 'bash or sh'} was found on the PATH."
    store = any("windowsapps" in t.lower() for t in tried)
    return None, (f"{len(tried)} found on the PATH, none of them runs ({'; '.join(tried[:4])})"
                  + (": the Windows Store shortcut does not run Python unless Python is installed from the Store." if store and kind == "python" else "."))


def _interpreter(kind: str) -> Optional[List[str]]:
    override = (os.environ.get("EVA_SCRIPT_PYTHON") or "").strip() if kind == "python" else ""
    key = (kind, override, os.environ.get("PATH", ""))
    hit = _probed.get(key)
    if hit is not None and (hit[0] is not None or time.monotonic() - hit[2] < _RECHECK_FAILED_SECONDS):
        return hit[0]
    prefix, why = _search(kind, override)
    _probed[key] = (prefix, why, time.monotonic())
    return prefix


def find_python() -> Optional[List[str]]:
    """The command prefix of a Python (3.8 or newer) that really runs on this machine, or None. Cached; see above."""
    return _interpreter("python")


def find_bash() -> Optional[List[str]]:
    """The command prefix of a bash that really runs (not the WSL launcher with no distribution), or None."""
    return _interpreter("bash")


def why_no_interpreter(path: pathlib.Path) -> str:
    """Why a script has no interpreter, and what to do, for the run's error message."""
    ext = path.suffix.lower()
    if ext in (".py", ".sh"):
        kind = "python" if ext == ".py" else "bash"
        override = (os.environ.get("EVA_SCRIPT_PYTHON") or "").strip() if kind == "python" else ""
        hit = _probed.get((kind, override, os.environ.get("PATH", "")))
        why = (hit[1] if hit else "") or "No interpreter was looked for yet."
        if kind == "python":
            return (f"{why} Install Python {'.'.join(map(str, _MIN_PYTHON))} or newer, or set EVA_SCRIPT_PYTHON to the full path of its python.exe, "
                    "or use a .bat or .ps1 script.")
        return f"{why} Install bash (Git for Windows, or WSL with a distribution), or use a .bat or .ps1 script." if _IS_WINDOWS else why
    return ""


def command_for(path: pathlib.Path) -> Optional[List[str]]:
    """
    The command line for a script, by extension; None when this machine has no interpreter for it (the caller says so).

    A frozen build (the packaged backend) has no Python of its own to hand a .py file: sys.executable there is the backend itself.
    """
    ext = path.suffix.lower()
    if ext == ".py":
        # a packaged backend has no Python of its own to hand a script (sys.executable is the backend): ask the machine, and check
        prefix = [sys.executable] if not getattr(sys, "frozen", False) else find_python()
        # -X utf8: the script prints UTF-8 whatever the console's code page is
        return [*prefix, "-X", "utf8", str(path)] if prefix else None
    if ext == ".ps1":
        exe = _which("pwsh", "powershell")
        return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)] if exe else None
    if ext in (".bat", ".cmd"):
        return [str(path)] if _IS_WINDOWS else None
    if ext == ".sh":
        prefix = find_bash()
        return [*prefix, str(path)] if prefix else None
    return None


class _Capture:
    """What one output stream has produced so far: the first `cap` bytes; the rest is read and dropped."""

    def __init__(self, cap: int):
        self.cap = cap
        self.data = bytearray()
        self.truncated = False
        self.done = asyncio.Event()

    async def drain(self, stream: Optional[asyncio.StreamReader]) -> None:
        try:
            while stream is not None:
                chunk = await stream.read(65536)
                if not chunk:
                    break
                room = self.cap - len(self.data)
                if room > 0:
                    self.data += chunk[:room]
                if len(chunk) > max(room, 0):
                    self.truncated = True
        finally:
            self.done.set()


def _decode(data: bytes, python: bool) -> str:
    if python:
        return data.decode("utf-8", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), errors="replace")


async def run_script(
    path: pathlib.Path,
    *,
    cwd: str,
    payload: Dict[str, Any],
    env_extra: Optional[Dict[str, str]] = None,
    cancel_token: Any = None,
    timeout: Optional[float] = None,
    max_output: Optional[int] = None,
) -> ScriptResult:
    """Run the script once and return how it ended. Never raises for a script's own failure."""
    timeout = float(timeout if timeout is not None else SCRIPT_TIMEOUT_SECONDS)
    cap = int(max_output if max_output is not None else SCRIPT_MAX_OUTPUT_BYTES)
    started = time.monotonic()
    cmd = await asyncio.to_thread(command_for, path)           # may run each candidate interpreter once: not on the event loop
    if cmd is None:
        needs = _INTERPRETER_NAME.get(path.suffix.lower(), "an interpreter")
        why = why_no_interpreter(path)
        return ScriptResult(outcome="not_started", command=[str(path)],
                            error=f"No interpreter for '{path.name}' on this machine (a {path.suffix.lower()} script needs {needs})."
                                  + (f" {why}" if why else ""))

    from utils.child_env import child_environment  # noqa: PLC0415
    env = child_environment(extra={"PYTHONIOENCODING": "utf-8", **(env_extra or {})})
    stdin_bytes = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=(not _IS_WINDOWS),     # own process group, so the whole tree can be signalled on POSIX
        )
    except Exception as exc:  # noqa: BLE001 -- FileNotFoundError, PermissionError, OSError: all "not started"
        return ScriptResult(outcome="not_started", command=cmd, error=f"The script could not be started: {exc}")

    out, err = _Capture(cap), _Capture(cap)
    tasks = [asyncio.ensure_future(out.drain(proc.stdout)), asyncio.ensure_future(err.drain(proc.stderr))]

    async def _feed() -> None:
        try:
            if proc.stdin is not None:
                proc.stdin.write(stdin_bytes)
                await proc.stdin.drain()
                proc.stdin.close()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                      # a script that does not read its input is fine

    tasks.append(asyncio.ensure_future(_feed()))
    waiter = asyncio.ensure_future(proc.wait())
    outcome = "exited"
    exited_at: Optional[float] = None
    try:
        while True:
            await asyncio.wait({waiter}, timeout=_POLL_SECONDS)
            now = time.monotonic()
            # proc.wait() only finishes once the output pipes are closed too, and something the script started can hold them
            # open after the script itself has exited; proc.returncode is set at the moment of exit
            if proc.returncode is not None:
                if exited_at is None:
                    exited_at = now
                if (out.done.is_set() and err.done.is_set()) or now - exited_at >= _PIPE_GRACE_SECONDS:
                    break
                continue
            if cancel_token is not None and getattr(cancel_token, "cancelled", False) is True:
                outcome = "cancelled"
                break
            if now - started >= timeout:
                outcome = "timeout"
                break
    except asyncio.CancelledError:
        await _stop(proc)
        for t in tasks + [waiter]:
            t.cancel()
        raise

    if outcome != "exited":
        await _stop(proc)
        try:
            await asyncio.wait_for(asyncio.gather(out.done.wait(), err.done.wait()), timeout=_KILL_GRACE_SECONDS)
        except Exception:  # noqa: BLE001 -- the pipes did not close: keep what was read
            pass
    for t in tasks + [waiter]:
        if not t.done():
            t.cancel()

    is_py = path.suffix.lower() == ".py"
    return ScriptResult(
        outcome=outcome,
        exit_code=proc.returncode if outcome == "exited" else None,
        stdout=_decode(bytes(out.data), is_py), stderr=_decode(bytes(err.data), is_py),
        error={"timeout": f"The script did not finish within {int(timeout)} seconds and was stopped.",
               "cancelled": "The run was cancelled and the script was stopped.", "exited": ""}[outcome],
        duration_ms=int((time.monotonic() - started) * 1000),
        truncated=bool(out.truncated or err.truncated),
        command=cmd,
    )


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Kill the script and everything it started; wait for it to be gone."""
    from core.shell.executor import _kill_descendants_best_effort  # noqa: PLC0415
    try:
        await _kill_descendants_best_effort(proc)
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.terminate()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=_KILL_GRACE_SECONDS)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()


@dataclass
class Classified:
    success: bool
    failure_class: str      # "" | "transient" | "permanent"
    error_type: str         # "" | ScriptTimeout | ScriptFailed | ScriptRetry | ScriptNotStarted | Cancelled
    message: str            # for the run record (empty on success)


def classify(result: ScriptResult) -> Classified:
    """How the run is recorded. See the module docstring for the rules."""
    if result.outcome == "not_started":
        return Classified(False, "permanent", "ScriptNotStarted", result.error)
    if result.outcome == "timeout":
        return Classified(False, "transient", "ScriptTimeout", result.error)
    if result.outcome == "cancelled":
        return Classified(False, "", "Cancelled", result.error)           # the daemon runner turns a cancel into a cancelled run
    if result.exit_code == 0:
        return Classified(True, "", "", "")
    tail = (result.stderr or result.stdout or "").strip().splitlines()
    last = tail[-1][:300] if tail else ""
    if result.exit_code == SCRIPT_RETRY_EXIT_CODE:
        return Classified(False, "transient", "ScriptRetry",
                          f"The script asked to be retried (exit code {result.exit_code})." + (f" Last line: {last}" if last else ""))
    return Classified(False, "permanent", "ScriptFailed",
                      f"The script failed (exit code {result.exit_code})." + (f" Last line: {last}" if last else ""))
