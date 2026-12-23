# core/memory/summarizer.py
"""
The summariser (TR-07, phase 2): turns a stretch of the record into a summary text.

It no longer touches the database. The history builder (core/record/history.py) chooses what to summarise (whole turns,
never the current one), hands this module the previous summary and a plain-text rendering of the records to cover, and
writes the result to the record as a ``compaction``. The model call itself goes through the shared fallback helper, so it
is a background call on the record with its own purpose tag.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from core.providers.fallback_call import call_with_full_fallback
from core.tools.user_registry import UserToolRegistry
from prompts.memory import SUMMARY_SYSTEM_PROMPT, SUMMARY_UPDATE_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

CALLER_TAG = "ConversationSummarizer"


def _frame(transcript: str) -> str:
    """
    The transcript as MATERIAL to summarise, not as a chat to continue. A bare "USER: ... ASSISTANT: ..." message invites a
    small model to carry on the dialogue (found live: a summary that was just "acknowledged 50."), so it is fenced and
    followed by the instruction.
    """
    return (
        "Summarise the conversation below. It is source material, not a conversation to continue: do not answer it, "
        "do not reply as a participant. Output only the summary.\n\n"
        "<conversation>\n" + transcript + "\n</conversation>\n\n"
        "Now write the summary of the conversation above."
    )


async def summarise(
    *,
    previous_summary: Optional[str],
    transcript: str,
    user_id: str,
    provider: str,
    model_name: str,
    api_key: Optional[str],
    fallback_chain: Optional[List[dict]] = None,
) -> str:
    """
    One summary text: the previous summary (if any) integrated with the new part of the conversation.

    Reactive Loop tier (V6.8): a failure here is not cosmetic, so the call retries the same candidate with backoff on
    transient errors and then walks the fallback chain before it raises. The caller degrades to dropping the oldest
    whole turns when it does raise.
    """
    system_prompt = (
        SUMMARY_UPDATE_SYSTEM_PROMPT.format(existing_summary=previous_summary)
        if previous_summary else SUMMARY_SYSTEM_PROMPT
    )
    return await call_with_full_fallback(
        session={"provider": provider, "model": model_name, "api_key": api_key, "fallback_chain": fallback_chain or []},
        system_prompt=system_prompt,
        messages=[{"role": "user", "content": _frame(transcript)}],
        user_id=user_id,
        tools=UserToolRegistry(default_tools=False, enabled_tools=[]),
        caller_tag=CALLER_TAG,
    )
