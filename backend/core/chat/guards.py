# core/chat/guards.py
"""
The checks that refuse a message before any work is done. Each raises ``ChatRejected``; none changes anything.

Shared by POST /chat and POST /executions/{id}/retry, so the same rules (a project that is paused or archived takes no new
work; one run at a time per conversation) cannot drift apart between the two routes.

Order matters and is kept by core/chat/submit.py: provider, then conversation and its project, then the run already going.
"""

from __future__ import annotations

from logging import getLogger
from typing import Any, Dict

from config.settings import get_user_session
from core.chat.errors import ChatRejected
from core.db.repository import DBRepo, ProjectRepo
from core.execution.models import ExecutionStatus
from core.execution.redis_registry import redis_execution_registry

logger = getLogger(__name__)

# A new message (or a retry) is refused while a run of the conversation is live: two runs writing to the same history can
# bypass the approvals the first one is waiting on (plan approval, tool approval, step extension). So the rule is written the
# safe way round: only a status that is known to be finished, or paused cleanly, lets a new run start. Any other status,
# including one added to ExecutionStatus later and not thought about here, blocks.
#   * completed / failed / aborted / cancelled: finished.
#   * awaiting_wakeup (P-19): the run ended cleanly and nothing is waiting on it; a separate run continues it when the
#     wakeup fires, so a new message is allowed meanwhile.
# A live run can always be left: cancel (POST /cancel), the approval endpoints, each gate's own timeout, and the watchdog
# (core/execution/worker.py) which aborts a run stuck in a state past its limit.
NOT_BLOCKING_STATUSES = frozenset({
    ExecutionStatus.COMPLETED.value,
    ExecutionStatus.FAILED.value,
    ExecutionStatus.ABORTED.value,
    ExecutionStatus.CANCELLED.value,
    ExecutionStatus.AWAITING_WAKEUP.value,
})
# Every status the enum has today that blocks (for tests and readers; the check itself is "not in NOT_BLOCKING_STATUSES").
ACTIVE_STATUSES = frozenset(s.value for s in ExecutionStatus) - NOT_BLOCKING_STATUSES


def check_provider_ready(user_id: str) -> Dict[str, Any]:
    """
    The session must have a provider and model, and they must still be usable. Returns the session.

    No hardcoded fallback (V6.4): EVA has no default model of its own, so an unconfigured session is a real 424, answered here,
    before any work is done, instead of being found out later through polling or SSE. ``error_code`` is stable for the
    frontend to key off; ``message`` is for humans.
    """
    session = get_user_session(user_id)
    if not session.get("provider") or not session.get("model"):
        raise ChatRejected(424, {
            "error_code": "provider_not_configured",
            "message": ("No provider/model configured for this session. "
                        "Configure one via POST /set-session before sending messages."),
        })

    # V6.59 Phase 5: the saved provider/model can have gone stale since /set-session (key removed, model unusable).
    # Reject with the reason instead of accepting the message and failing in the background. A usable fallback keeps the
    # request alive: the worker promotes it.
    from core.providers.usability import plan_run  # noqa: PLC0415
    plan = plan_run(session["provider"], session["model"], session.get("fallback_chain"))
    if not plan.ok:
        problem = plan.primary_problem
        raise ChatRejected(problem.status_code, {
            "error_code": "provider_not_usable",
            "reason": problem.reason,
            "provider": problem.provider,
            "model": problem.model,
            "message": plan.failure_message(),
        })
    return session


async def ensure_conversation_exists(db, conversation_id, user_id: str):
    """
    The conversation a retry would run on must still exist and be the user's. Returns it. (Chat finds its conversation in
    core/chat/conversation.py; a retry gets it here, with an error code the client can key off.)
    """
    conversation = await DBRepo.get_conversation(db, conversation_id) if conversation_id else None
    if conversation is None or conversation.user_id != user_id:
        raise ChatRejected(404, {
            "error_code": "conversation_not_found",
            "message": "The conversation of this execution no longer exists, so it cannot be retried.",
        })
    return conversation


async def ensure_project_accepts_new_conversation(db, project_id: str, user_id: str) -> None:
    """A new conversation can be linked only to a project that exists, is the user's and is active."""
    project = await ProjectRepo.get(db, project_id=project_id, user_id=user_id)
    if project is None:
        raise ChatRejected(404, "Project not found.")
    if project.status == "archived":
        raise ChatRejected(403, "Cannot start a conversation in an archived project.")
    if project.status == "paused":
        raise ChatRejected(403, "Project is paused. Resume it (set status=active) before linking new conversations.")


async def ensure_project_accepts_messages(db, conversation, user_id: str, *, retry: bool = False) -> None:
    """
    The project may have been paused or archived after the conversation was created: then no new message (or retry) is
    allowed. A conversation with no project, or whose project is gone, is not blocked.
    """
    project_id = getattr(conversation, "project_id", None)
    if not project_id:
        return
    project = await ProjectRepo.get(db, project_id=project_id, user_id=user_id)
    if project is None:
        return
    if project.status == "archived":
        raise ChatRejected(403, "This project is archived. A run cannot be retried." if retry
                           else "This project is archived. No new messages are allowed.")
    if project.status == "paused":
        raise ChatRejected(403, "This project is paused. Resume it (set status=active) before retrying." if retry
                           else "This project is paused. Resume it (set status=active) before sending new messages.")


async def ensure_no_active_execution(conversation_id: str, user_id: str, *, then: str = "sending a new message") -> None:
    """
    Refuse (409) while a run of this conversation is going. The broker's conversation -> run mapping says which run is the
    latest. If the broker cannot be asked the request is let through: the check is a safety net, not a gate that may take the
    chat down with it.
    """
    try:
        broker = await redis_execution_registry.connect()
        active_execution_id = await broker.get(f"conversation:{conversation_id}")
        if not active_execution_id:
            return
        status = await broker.hget(f"execution:{active_execution_id}", "status")
        if status is None or status in NOT_BLOCKING_STATUSES:    # None: the broker has forgotten the run
            return
        logger.warning(
            "Chat rejected: execution already active for conversation",
            extra={"conversation_id": conversation_id, "active_execution_id": active_execution_id,
                   "status": status, "user_id": user_id},
        )
        refusal = ChatRejected(409, (
            f"A response is already in progress for this conversation (status: {status}). "
            f"Please wait for it to complete or cancel it before {then}."))
    except Exception as exc:  # noqa: BLE001 — non-fatal: log and let the request through
        logger.warning("Could not check active execution status — allowing it through", exc_info=exc,
                       extra={"conversation_id": conversation_id})
        return
    raise refusal
