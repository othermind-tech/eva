# core/record/context.py
"""
The record writer of the execution that is running, carried in a context variable.

A background model call (summary, title, memory, project update) is made deep inside helpers that know nothing about
the conversation. The worker sets the writer once at the start of an execution; every task the execution creates
inherits it, and the shared call helpers (core/providers/fallback_call.py) put their call on the record without
every caller having to pass anything.
"""

from __future__ import annotations

import contextvars
from typing import Optional

from core.record.recorder import RecordWriter

_current: contextvars.ContextVar[Optional[RecordWriter]] = contextvars.ContextVar("eva_record_writer", default=None)


def set_current(writer: Optional[RecordWriter]) -> contextvars.Token:
    return _current.set(writer)


def reset(token: contextvars.Token) -> None:
    _current.reset(token)


def get_current() -> Optional[RecordWriter]:
    return _current.get()


def writer_for(user_id: str, conversation_id: str) -> RecordWriter:
    """
    The running execution's writer if it is for this conversation, else a fresh one (the folder is found on disk).

    A daemon run has no conversation: its execution's conversation id is the daemon's id and its writer is the run's own stream.
    That writer is returned for the daemon's id too. Before (2026-12-02) only a conversation id matched, so everything a daemon
    run put on the record through here (a subagent's lane, an approval, an error) was written to a stray ``conversations/<daemon id>``
    folder instead of under the run.
    """
    current = _current.get()
    if current is not None and not current.lane:
        if current.conversation_id == conversation_id:
            return current
        if getattr(current.ref, "kind", None) == "daemon_run" and getattr(current.ref, "daemon_id", None) == conversation_id:
            return current
    return RecordWriter.for_conversation(user_id, conversation_id)


async def record_event(execution, kind: str, canon: dict) -> None:
    """
    Put an event of a running execution (a gate opening or closing, a plan) on its conversation's record.
    Shadow mode: never raises, does nothing when the execution has no conversation.
    """
    try:
        user_id = getattr(execution, "user_id", None)
        conversation_id = getattr(execution, "conversation_id", None)
        if not user_id or not conversation_id:
            return
        writer = writer_for(user_id, conversation_id)
        await writer.event(kind, {"execution_id": getattr(execution, "execution_id", None), **canon})
    except Exception:
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).debug("Could not record %s event", kind, exc_info=True)


async def record_error(execution, message: str, *, error_type: Optional[str] = None, provider: Optional[str] = None) -> None:
    """
    The failure that ended a run, as the user saw it, goes on the conversation record so a reload still shows it. It is a
    notice only: the model never reads it back (the history builder ignores it). Never raises.
    """
    canon = {"message": str(message or "")[:2000]}
    if error_type:
        canon["error_type"] = str(error_type)
    if provider:
        canon["provider"] = str(provider)
    await record_event(execution, "error", canon)


def lane_sink(execution, agent_label: str):
    """
    A writer for one subagent invocation: its own folder (``lanes/{label}-{id}``) under the parent conversation's
    record. Returns None when the parent has no conversation. Never raises.
    """
    try:
        import uuid  # noqa: PLC0415
        user_id = getattr(execution, "user_id", None)
        conversation_id = getattr(execution, "conversation_id", None)
        if not user_id or not conversation_id:
            return None
        parent = writer_for(user_id, conversation_id)
        return parent.lane_writer(f"{agent_label}-{uuid.uuid4().hex[:8]}", execution_id=getattr(execution, "execution_id", None))
    except Exception:
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).debug("Could not open a subagent lane", exc_info=True)
        return None
