# core/chat/prompt.py
"""
What is done to the user's text before it is recorded: the UserPromptSubmit hooks (which can refuse it), then PII redaction.
"""

from __future__ import annotations

from logging import getLogger
from typing import Any, Dict

from core.chat.errors import ChatRejected
from core.hooks import HookRunner
from utils.workspace import get_user_workspace

logger = getLogger(__name__)


async def apply_prompt_policies(message: str, *, user_id: str, session_id: str, conversation_id: str,
                                session: Dict[str, Any]) -> str:
    """
    Returns the text to record, route and send on.

    1. UserPromptSubmit hooks (B-064): blocking; they can deny the prompt, not change it. They see what the user actually
       typed, so a policy hook is judged on the real text.
    2. PII redaction (S-03), opt-in (off by default, no cost then): applied after the decision above and before the message is
       persisted, so a redacted message is what is stored, journaled, routed and sent to the model: nothing sensitive touches
       disk or a log, not just "what leaves for the provider".
    """
    hook_definitions = session.get("tool_hooks") or []
    if hook_definitions:
        response = await HookRunner.fire_prompt_submit(
            prompt=message,
            hook_definitions=hook_definitions,
            user_id=user_id,
            session_id=session_id,
            workspace_root=get_user_workspace(user_id),
        )
        if response.blocked:
            logger.warning("UserPromptSubmit hook blocked message",
                           extra={"user_id": user_id, "reason": response.reason})
            raise ChatRejected(403, response.reason or "Message blocked by hook policy.")

    if session.get("pii_redaction_enabled"):
        from core.security.pii_redactor import redact_pii  # noqa: PLC0415
        redacted, count = redact_pii(message)
        if count > 0:
            logger.info("PII redacted from user message",
                        extra={"user_id": user_id, "conversation_id": conversation_id, "count": count})
            message = redacted
    return message
