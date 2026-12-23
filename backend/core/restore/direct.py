# core/restore/direct.py
"""
Writers that change files without going through ToolDispatcher (TR-09): the project artifact updater (it rewrites the
project's .eva files after a turn) and the "promote files to a project" endpoint. They call the same hook, so a rewind puts
those files back as well. Never raises: a restore point that cannot be saved must not stop the write (the same rule as
the dispatcher hook, row 13).

    token = await begin_write(user_id, conversation_id, project_id, paths, tool="...")
    try:
        ... change the files ...
    finally:
        await finish_write(token)

Not covered on purpose: user-driven management endpoints (skills, hooks, project uploads) are the user's own actions, not
something the conversation did, so a rewind does not undo them.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Iterable, Optional

import config.settings as _settings
from core.record.backend import StreamRef, get_backend
from core.restore import hook as _hook

logger = logging.getLogger(__name__)


async def begin_write(user_id: Optional[str], conversation_id: Optional[str], project_id: Optional[str],
                      paths: Iterable[str], *, tool: str, call_id: str = "direct") -> Optional[_hook.Tracked]:
    """Save before-images of ``paths`` for this conversation's current turn. None when there is nothing to track."""
    if not _settings.RESTORE_ENABLED or not isinstance(user_id, str) or not isinstance(conversation_id, str) \
            or not user_id or not conversation_id:
        return None
    try:
        ref = StreamRef.conversation(user_id, conversation_id, project_id if isinstance(project_id, str) else None)
        if not get_backend().exists(ref):
            return None                          # a daemon-shaped id, or a conversation with no record: nothing to rewind
        execution = SimpleNamespace(user_id=user_id, conversation_id=conversation_id, execution_id=None,
                                    parent_project_id=project_id if isinstance(project_id, str) else None)
        tool_cls = SimpleNamespace(effects=("file",), effect_line=None,
                                   effect_paths=lambda _execution, _arguments, _p=list(paths): _p)
        return await _hook.begin(execution, tool_cls, tool, f"{call_id}:{tool}", {})
    except Exception:
        logger.warning("Could not start a restore point for %s", tool, exc_info=True)
        return None


async def finish_write(token: Optional[_hook.Tracked]) -> None:
    if token is None:
        return
    try:
        await _hook.finish(token, {})
    except Exception:
        logger.warning("Could not finish a restore point for %s", token.tool_name, exc_info=True)
