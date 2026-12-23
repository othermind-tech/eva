# core/execution/gate_wait.py
"""
Waiting for the user's decision at a pause (plan approval, the step limit), so that Stop ends the wait; and saying why a run that
ended at a pause or an approval was cancelled.

Both gates waited with one blocking pop for up to an hour: a stopped run showed as cancelled while its worker still sat at the
question. The tool-approval gate already watches for a cancel (core/tools/approval.py); this gives the other two the same.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Tuple

import config.settings as _settings

logger = logging.getLogger(__name__)


def cancel_reason_of(execution: Any) -> str:
    """Why a run that is ending as cancelled was cancelled: what the gate that ended it noted, else the user."""
    reason = getattr(execution, "cancel_reason", "")
    return reason if isinstance(reason, str) and reason else "user"


async def note_approval_timeout(execution: Any, what: str) -> None:
    """
    Nobody answered ``what`` ("plan", or a tool's name) in time, and that ends the run. Kept on the run and in the broker, so the
    chat's stream can say so instead of "cancelled by user".
    """
    execution.cancel_reason = "approval_timeout"
    execution.cancel_detail = what
    try:
        from core.execution.redis_registry import redis_execution_registry  # noqa: PLC0415
        await redis_execution_registry.update_execution(execution.execution_id, cancel_detail=what)
    except Exception:  # noqa: BLE001 -- the run ends the same; only the sentence is less exact
        logger.debug("Could not note an approval timeout", exc_info=True)


def cancelled_payload(reason: Any, detail: Any) -> dict:
    """The `cancelled` frame of the chat stream: ``reason`` is "user" or "approval_timeout", the latter with a sentence."""
    if reason != "approval_timeout":
        return {"reason": "user"}                   # a Stop, a refused tool call, a rejected plan: the user did it
    asked = "the plan" if detail == "plan" else (f"'{detail}'" if detail else "the request")
    return {"reason": "approval_timeout", "message": f"Nobody approved {asked} in time."}


async def wait_for_decision(execution: Any, client: Any, key: str, timeout_seconds: int) -> Tuple[Any, bool]:
    """
    Pop the user's decision from ``key``, giving up after ``timeout_seconds``.
    Returns (what the pop returned: None on a timeout, True when the run was cancelled while it waited).
    """
    from core.tools.approval import _cancelled_meanwhile  # noqa: PLC0415

    pop = asyncio.ensure_future(client.blpop(key, timeout=timeout_seconds))
    try:
        while True:
            done, _pending = await asyncio.wait({pop}, timeout=_settings.APPROVAL_CANCEL_POLL_SECONDS)
            if done:
                return pop.result(), False                  # an answer that arrived wins over a stop that came with it
            if await _cancelled_meanwhile(execution, client):
                return None, True
    finally:
        if not pop.done():
            pop.cancel()
