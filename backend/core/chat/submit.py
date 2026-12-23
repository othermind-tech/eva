# core/chat/submit.py
"""
POST /chat, the part that is not HTTP: validate, record the message, start the run, answer 202.

    check_provider_ready            -> 424 when no usable provider/model
    resolve_conversation            -> 400 / 404 / 403 (project) or a new conversation
    ensure_project_accepts_messages -> 403 for an existing conversation in a paused/archived project
    ensure_no_active_execution      -> 409 while a run of this conversation is going
    apply_prompt_policies           -> 403 when a hook refuses; PII redaction
    record the user message         -> 409 for a conversation without a record, 500 if it cannot be written
    route the intent, create the run, enqueue the job

No execution logic here: the worker runs the job. The route (api/chat.py) only turns ``ChatRejected`` into an HTTP error.
"""

from __future__ import annotations

import asyncio
from logging import getLogger
from typing import Any, Dict, Optional

from core.chat.conversation import ensure_conversation_has_a_record, resolve_conversation
from core.chat.errors import ChatRejected
from core.chat.guards import check_provider_ready, ensure_no_active_execution, ensure_project_accepts_messages
from core.chat.prompt import apply_prompt_policies
from core.db.repository import DBRepo
from core.execution import execution_registry
from core.execution.intent_router import intent_router
from core.execution.redis_registry import redis_execution_registry

logger = getLogger(__name__)


async def submit_chat(db, *, user_id: str, session_id: str, message: str,
                      conversation_id: Optional[str] = None, project_id: Optional[str] = None) -> Dict[str, Any]:
    """Accept one user message. Returns the 202 body; raises ChatRejected when the message must be refused."""
    logger.info("Chat request received", extra={
        "user_id": user_id, "session_id": session_id,
        "conversation_id": conversation_id, "message_length": len(message)})

    session = check_provider_ready(user_id)

    existing = bool(conversation_id)
    conv = await resolve_conversation(db, conversation_id=conversation_id, project_id=project_id,
                                      user_id=user_id, session_id=session_id)
    conversation_id = conv.id
    logger.info("Conversation ready", extra={"conversation_id": conversation_id, "user_id": user_id})

    if existing:                      # a new conversation has no earlier run and was checked against its project above
        await ensure_project_accepts_messages(db, conv, user_id)
        await ensure_no_active_execution(conversation_id, user_id)
        from core import chat_messages as _chat_messages  # noqa: PLC0415
        await _chat_messages.user_wrote(conversation_id)       # P-30: the user stepped in: messages may wake this chat again

    try:
        message = await apply_prompt_policies(message, user_id=user_id, session_id=session_id,
                                              conversation_id=conversation_id, session=session)
        user_message_id = await _record_user_message(db, conv, message, existing=existing, user_id=user_id)
    except BaseException:
        # A new conversation exists only to hold this message. If the message is refused (a hook) or cannot be written, do not
        # leave an empty conversation in the user's list.
        if not existing:
            await _discard_new_conversation(db, user_id, conversation_id)
        raise

    # 3-layer routing: session override -> heuristics -> LLM
    execution_mode = (await intent_router.route(message=message, user_id=user_id)).value   # "conversational" | "plan_execute"
    logger.info("Intent routing complete", extra={
        "conversation_id": conversation_id, "user_id": user_id, "execution_mode": execution_mode,
        "message_length": len(message)})

    await _log_previous_execution(conversation_id)

    # The record is made here; the worker starts it.
    execution = await execution_registry.create_execution_record(
        conversation_id=conversation_id, user_id=user_id, session_id=session_id,
        execution_mode=execution_mode, initial_message=message)
    logger.info("Execution record created", extra={
        "execution_id": execution.execution_id, "conversation_id": conversation_id, "user_id": user_id,
        "execution_mode": execution_mode})

    await redis_execution_registry.enqueue_job(execution.execution_id)
    logger.info("Execution job enqueued", extra={"execution_id": execution.execution_id, "conversation_id": conversation_id})

    return {
        "conversation_id": conversation_id,
        "execution_id": execution.execution_id,
        "status": "accepted",
        "execution_mode": execution_mode,
        "user_message_id": user_message_id,
    }


async def _record_user_message(db, conv, message: str, *, existing: bool, user_id: str) -> str:
    """Put the user's message on the conversation record (its transcript) and bump the conversation in the list."""
    conversation_id = conv.id
    project_id = getattr(conv, "project_id", None)
    try:
        ensure_conversation_has_a_record(conversation_id, existing=existing)
        from core.record.recorder import RecordWriter  # noqa: PLC0415
        user_message_id = await RecordWriter.for_conversation(user_id, conversation_id, project_id=project_id).user_message(message)
        try:
            await DBRepo.touch_conversation(db, conversation_id)                    # the list is newest-first
        except Exception:                                                           # noqa: BLE001
            logger.debug("Could not bump the conversation's updated_at", exc_info=True)
        logger.info("User message persisted", extra={"conversation_id": conversation_id, "user_id": user_id})
        return user_message_id
    except ChatRejected:
        raise                         # the 409 for a conversation that predates the record is not a write failure
    except Exception as exc:          # noqa: BLE001
        logger.error("Failed to persist user message", exc_info=exc,
                     extra={"conversation_id": conversation_id, "user_id": user_id})
        raise ChatRejected(500, "Failed to persist user message") from exc


async def _discard_new_conversation(db, user_id: str, conversation_id: str) -> None:
    """Remove a conversation that was created for a message that did not go through (its row and any record it started)."""
    try:
        from core.record import layout  # noqa: PLC0415
        await asyncio.to_thread(layout.delete_conversation, user_id, conversation_id)
        conv = await DBRepo.get_conversation(db, conversation_id)
        if conv is not None:
            await db.delete(conv)
            await db.commit()
        logger.info("Discarded the empty conversation of a message that did not go through",
                    extra={"conversation_id": conversation_id, "user_id": user_id})
    except Exception:                  # noqa: BLE001 — never hide the error that led here
        logger.warning("Could not discard the empty conversation", exc_info=True,
                       extra={"conversation_id": conversation_id, "user_id": user_id})


async def _log_previous_execution(conversation_id: str) -> None:
    """
    Debug aid: what the broker maps this conversation to, BEFORE create_execution_record overwrites it. Never affects the
    request.
    """
    try:
        broker = await redis_execution_registry.connect()
        previous = await broker.get(f"conversation:{conversation_id}")
        status = await broker.hget(f"execution:{previous}", "status") if previous else None
        logger.debug("chat pre-create — conversation→execution broker snapshot", extra={
            "conversation_id": conversation_id, "prev_execution_id": previous, "prev_execution_status": status})
    except Exception as exc:          # noqa: BLE001
        logger.debug("chat pre-create broker snapshot failed (non-fatal): %s", exc)
