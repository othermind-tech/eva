# core/daemons/scripts.py
"""
Scripts that script-mode daemons run (P-05a).

A script-mode daemon (``DaemonConfig.execution_mode == "script"``) runs one saved script on every run and makes no model call: the
disk-space report every morning, the home-automation call at a set time. This module is the store for those scripts.

Where a script comes from, and why a run can trust it
-----------------------------------------------------
A script is saved through ``save()``, reached from two places that both show the user the whole script first: the ``script_save``
tool (an agent writes it; the approval prompt shows all of it) and ``POST /daemon-scripts`` (the user uploads it). ``save()`` writes
the file and records its SHA-256 in the ``daemon_scripts`` table. A run calls ``verify()`` and refuses a script whose file no longer
matches the recorded hash, so a change made behind the controlled path (a shell command, an editor, a file tool) never runs
unattended. The folder is also on the protected-path list, so a file tool that aims at it must ask the user first.

Nothing here runs anything; ``core/daemons/script_runner.py`` does that.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import pathlib
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from sqlalchemy import and_, select

from config.settings import SCRIPT_MAX_BYTES
from core.db.models import DaemonConfig, DaemonScript
from core.db.session import AsyncSessionLocal

logger = logging.getLogger(__name__)

# Interpreters are chosen by the file's extension (core/daemons/script_runner.py). Nothing else can be saved: a file without a known
# extension would have no defined way to run.
ALLOWED_EXTENSIONS: Tuple[str, ...] = (".py", ".ps1", ".bat", ".cmd", ".sh")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}$")


class ScriptError(ValueError):
    """A script cannot be saved, read or run as asked. The message is for the user (or the model) and says what to change."""


class ScriptInUse(ScriptError):
    """The script is still used by one or more daemons."""

    def __init__(self, name: str, daemons: List[str]):
        super().__init__(f"The script '{name}' is used by the daemon(s): {', '.join(daemons)}. Change or delete those first.")
        self.daemons = daemons


def validate_name(name: str) -> str:
    """The script's file name, checked: a plain name, at most 63 characters, with one of the allowed extensions."""
    name = (name or "").strip()
    if not name:
        raise ScriptError("The script name must not be empty.")
    if not _NAME_RE.match(name) or ".." in name:
        raise ScriptError(
            "The script name may use letters, digits, '_', '-' and '.', must start with a letter or digit, and be at most "
            "63 characters (no folders, no spaces)."
        )
    if pathlib.PurePath(name).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise ScriptError(f"The script name must end in one of: {', '.join(ALLOWED_EXTENSIONS)} (the extension picks the interpreter).")
    return name


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def script_path(user_id: str, name: str) -> pathlib.Path:
    from utils.workspace import get_user_scripts_dir  # noqa: PLC0415 -- creates the folder on first use
    return get_user_scripts_dir(user_id) / validate_name(name)


@dataclass
class Verified:
    ok: bool
    path: Optional[pathlib.Path] = None
    reason: str = ""            # what to tell the user when not ok
    sha256: str = ""


def _write_atomic(path: pathlib.Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def danger_warning(content: str, name: str) -> Optional[str]:
    """
    An advisory warning when a line of the script matches EVA's shell deny-list (the same scan hook scripts get at upload,
    B-052). It never blocks: the user's decision is the approval; this only puts a name on what looks risky.
    """
    try:
        from core.shell.safety import ShellSafety  # noqa: PLC0415
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            result = ShellSafety.check(cmd=line.split(), workspace_root="/")
            if result.blocked:
                return f"Script '{name}' has a line that looks dangerous: '{line[:80]}' ({result.reason})."
    except Exception:  # noqa: BLE001 -- advisory only
        pass
    return None


class ScriptRegistry:
    """The saved scripts of every user. All methods take the user id; one user never sees another's script."""

    async def save(self, user_id: str, name: str, content: str | bytes, description: Optional[str] = None) -> dict:
        """
        Write the script and record its hash. Returns {name, size_bytes, sha256, created, warning}.
        Raises ScriptError for a bad name, an empty or oversized script, or content that is not text.
        """
        name = validate_name(name)
        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        if not data.strip():
            raise ScriptError("The script is empty.")
        if len(data) > SCRIPT_MAX_BYTES:
            raise ScriptError(f"The script is {len(data) // 1024} KB; the most that can be saved is {SCRIPT_MAX_BYTES // 1024} KB.")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ScriptError("The script must be UTF-8 text.") from None
        if "\x00" in text:
            raise ScriptError("The script must be text (it contains a NUL byte).")

        path = script_path(user_id, name)
        digest = sha256_hex(data)
        await asyncio.to_thread(_write_atomic, path, data)
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(DaemonScript).where(
                and_(DaemonScript.user_id == user_id, DaemonScript.name == name)))).scalar_one_or_none()
            created = row is None
            if row is None:
                row = DaemonScript(user_id=user_id, name=name, description=description, size_bytes=len(data), sha256=digest)
                db.add(row)
            else:
                row.size_bytes, row.sha256 = len(data), digest
                if description is not None:
                    row.description = description
            await db.commit()
        warning = danger_warning(text, name)
        if warning:
            logger.warning("[SCRIPT SAVE] %s", warning, extra={"user_id": user_id})
        logger.info("Daemon script saved", extra={"user_id": user_id, "script_name": name, "size_bytes": len(data), "new_script": created})   # not "created": a reserved LogRecord field
        return {"name": name, "size_bytes": len(data), "sha256": digest, "created": created, "warning": warning}

    async def get(self, user_id: str, name: str) -> Optional[DaemonScript]:
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(DaemonScript).where(
                and_(DaemonScript.user_id == user_id, DaemonScript.name == name)))).scalar_one_or_none()

    async def list(self, user_id: str) -> List[DaemonScript]:
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(DaemonScript).where(DaemonScript.user_id == user_id)
                                     .order_by(DaemonScript.name))).scalars().all()
        return list(rows)

    async def read(self, user_id: str, name: str) -> Optional[str]:
        """The file's current text, or None when there is no such script (or its file is gone)."""
        if await self.get(user_id, name) is None:
            return None
        try:
            data = await asyncio.to_thread(script_path(user_id, name).read_bytes)
        except OSError:
            return None
        return data.decode("utf-8", errors="replace")

    async def daemons_using(self, user_id: str, name: str) -> List[str]:
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(DaemonConfig.name).where(and_(
                DaemonConfig.user_id == user_id, DaemonConfig.execution_mode == "script",
                DaemonConfig.script_name == name)))).scalars().all()
        return sorted(rows)

    async def delete(self, user_id: str, name: str) -> bool:
        """Delete the script (file and record). Raises ScriptInUse while a daemon uses it; False when there is none."""
        row = await self.get(user_id, name)
        if row is None:
            return False
        users = await self.daemons_using(user_id, name)
        if users:
            raise ScriptInUse(name, users)
        try:
            await asyncio.to_thread(script_path(user_id, name).unlink, True)
        except OSError as exc:
            logger.warning("Could not delete the script file", extra={"user_id": user_id, "script_name": name, "error": str(exc)})
        async with AsyncSessionLocal() as db:
            current = (await db.execute(select(DaemonScript).where(
                and_(DaemonScript.user_id == user_id, DaemonScript.name == name)))).scalar_one_or_none()
            if current is not None:
                await db.delete(current)
                await db.commit()
        return True

    async def verify(self, user_id: str, name: str) -> Verified:
        """
        Is this script safe to run now? It must be saved, its file must exist, and the file must hash to what was saved.
        `reason` is the sentence for the run record when it is not.
        """
        try:
            path = script_path(user_id, name)
        except ScriptError as exc:
            return Verified(False, reason=str(exc))
        row = await self.get(user_id, name)
        if row is None:
            return Verified(False, reason=f"No saved script named '{name}'. Save it first (script_save, or upload it).")
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError:
            return Verified(False, reason=f"The file of script '{name}' is missing. Save the script again.")
        digest = sha256_hex(data)
        if digest != row.sha256:
            return Verified(
                False, path=path, sha256=digest,
                reason=(f"The script '{name}' was changed after it was saved (its content no longer matches what was saved), "
                        "so it was not run. Save it again (with script_save, or upload it again) to approve the new content."),
            )
        return Verified(True, path=path, sha256=digest)


script_registry = ScriptRegistry()


async def check_script_mode(user_id: str, execution_mode: Optional[str], script_name: Optional[str]) -> Optional[str]:
    """
    The reason a daemon cannot be saved in this mode, or None when it can: script mode needs the name of a script that has been
    saved (and still matches what was saved). A daemon in "agent" mode is not checked. Used by the API and the daemon tools so the
    rule is the same everywhere.
    """
    if (execution_mode or "agent") == "agent":
        return None
    if execution_mode != "script":
        return f"execution_mode must be 'agent' or 'script', not '{execution_mode}'."
    if not (script_name or "").strip():
        return "A daemon in script mode needs script_name: the name of a saved script (see script_list)."
    verified = await script_registry.verify(user_id, script_name.strip())
    if not verified.ok:
        return verified.reason
    return None
