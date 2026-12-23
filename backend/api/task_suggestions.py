# api/task_suggestions.py
"""
Suggest a task (2026-12-06, slice 1 of the project-manager plan): the cards the model offered, and what the user does with them.

  GET  /task-suggestions                       the user's cards, newest first, without their prompts. ``?status=`` one or several of
                                               open, started, dismissed, withdrawn, expired (default: open); ``?conversation_id=`` the cards one
                                               chat offered; ``?started_conversation_id=`` the card a chat was started from (its parent);
                                               ``?project_id=``; ``?limit=`` (1 to 200)
  GET  /task-suggestions/{id}                  one card, with its full prompt
  POST /task-suggestions/{id}/start            the user starts it: a new chat whose first message is the prompt; the run begins at once and the
                                               answer is the usual 202 body of POST /chat plus the card. Optional body: ``prompt`` (the user edited
                                               the text) and ``project_id`` (omitted: the project of the chat that offered it; null: no project)
  POST /task-suggestions/{id}/dismiss          the user declines it

The chat stream carries ``task_suggested`` when the model offers one; the app-wide feed carries ``task.suggested`` and
``task.suggestion_resolved`` (outcome: started, dismissed, withdrawn, reopened). A card is also a row of type ``suggestion`` in the chat's
history (join on ``detail.suggestion_id``; the row says what was offered, the card says what became of it).

Starting takes the card out of ``open`` first (one conditional update): two clicks start one chat, the second is a 409. A refusal of the new
chat (no usable model, a project that no longer accepts chats, a rate limit) puts the card back to open and answers with the same error
POST /chat would give. The click is the consent: the new chat runs under the user's usual approval settings.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api import deps as _deps
from config import settings as _settings
from core import task_suggestions as _cards
from core.auth.dependencies import get_chat_auth, get_current_auth
from core.chat.errors import ChatRejected
from core.chat.submit import submit_chat

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/task-suggestions", tags=["Task suggestions"])


class TaskSuggestionCard(BaseModel):
    id: str
    conversation_id: str                         # the chat that offered it
    execution_id: Optional[str] = None           # the run that offered it
    project_id: Optional[str] = None
    title: str
    description: str = ""
    prompt: Optional[str] = None                 # only in GET /task-suggestions/{id} and the start answer
    status: str                                  # open | started | dismissed | withdrawn | expired
    created_at: Optional[str] = None
    resolved_at: Optional[str] = None
    resolved_by: Optional[str] = None            # user | model | rewind | expired
    resolution_note: Optional[str] = None        # why the model withdrew it
    started_conversation_id: Optional[str] = None
    started_execution_id: Optional[str] = None


class TaskSuggestionList(BaseModel):
    suggestions: List[TaskSuggestionCard] = []


class StartRequest(BaseModel):
    prompt: Optional[str] = Field(default=None, max_length=_settings.TASK_SUGGESTION_PROMPT_MAX)    # the user's own edit of the first message
    project_id: Optional[str] = None                                                              # omitted: the offering chat's project


class StartedTask(BaseModel):
    suggestion: TaskSuggestionCard
    conversation_id: str
    execution_id: str
    status: str = "accepted"
    execution_mode: Optional[str] = None
    user_message_id: Optional[str] = None


def _statuses(raw: Optional[str]) -> Optional[List[str]]:
    if not raw:
        return None
    wanted = [part.strip() for part in raw.split(",") if part.strip()]
    bad = [w for w in wanted if w not in _cards.STATUSES]
    if bad:
        raise HTTPException(status_code=422, detail=f"Unknown status: {', '.join(bad)} (use {', '.join(_cards.STATUSES)})")
    return wanted


@router.get("", response_model=TaskSuggestionList)
async def list_suggestions(status: Optional[str] = None, conversation_id: Optional[str] = None, started_conversation_id: Optional[str] = None,
                           project_id: Optional[str] = None, limit: int = Query(default=_cards.MAX_LIST, ge=1, le=_cards.MAX_LIST),
                           auth=Depends(get_current_auth)):
    found = await _cards.list_for_user(auth["user_id"], status=_statuses(status), conversation_id=conversation_id,
                                       started_conversation_id=started_conversation_id, project_id=project_id, limit=limit)
    return TaskSuggestionList(suggestions=[TaskSuggestionCard(**c) for c in found])


@router.get("/{suggestion_id}", response_model=TaskSuggestionCard)
async def get_suggestion(suggestion_id: str, auth=Depends(get_current_auth)):
    card = await _cards.get(suggestion_id, user_id=auth["user_id"])
    if card is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    return TaskSuggestionCard(**card)


async def _must_be_open(suggestion_id: str, user_id: str) -> Dict[str, Any]:
    card = await _cards.get(suggestion_id, user_id=user_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    if card["status"] != _cards.OPEN:
        raise HTTPException(status_code=409, detail=f"This suggestion is no longer open (it is {card['status']}).")
    return card


@router.post("/{suggestion_id}/dismiss", response_model=TaskSuggestionCard)
async def dismiss_suggestion(suggestion_id: str, auth=Depends(get_current_auth)):
    user_id = auth["user_id"]
    await _must_be_open(suggestion_id, user_id)
    card = await _cards.dismiss(suggestion_id, user_id=user_id)
    if card is None:                               # settled by someone else between the check and the update
        raise HTTPException(status_code=409, detail="This suggestion is no longer open.")
    await _cards.announce_resolved(user_id, card, outcome="dismissed")
    return TaskSuggestionCard(**card)


async def _name_from_card(user_id: str, conversation_id: str, title: str) -> None:
    """
    P-30 (2026-12-08): the chat started from a card is named by the card's title, which its parent wrote, so it has its name from
    its first moment (its first report to its parent named it "Untitled chat" before). The title generator leaves a named chat alone;
    the user can rename it. Never raises.
    """
    try:
        from core.db.models import Conversation  # noqa: PLC0415
        from core.db.session import AsyncSessionLocal  # noqa: PLC0415
        from core.events_publisher import publish_conversation_titled  # noqa: PLC0415
        async with AsyncSessionLocal() as db:
            conv = await db.get(Conversation, conversation_id)
            if conv is None or conv.user_id != user_id or (conv.title and conv.title not in ("", "Untitled")):
                return
            conv.title = title
            await db.commit()
        await publish_conversation_titled(user_id=user_id, conversation_id=conversation_id, title=title)
    except Exception:  # noqa: BLE001
        logger.debug("Could not name a chat from its card", exc_info=True)


@router.post("/{suggestion_id}/start", response_model=StartedTask)
async def start_suggestion(suggestion_id: str, body: Optional[StartRequest] = None, auth=Depends(get_chat_auth), db=Depends(_deps.get_db)):
    user_id = auth["user_id"]
    offered = await _must_be_open(suggestion_id, user_id)
    prompt = offered["prompt"]
    project_id = offered.get("project_id")
    if body is not None:
        if body.prompt is not None:
            try:
                _t, _d, prompt = _cards.normalise(offered["title"], offered["description"], body.prompt)
            except _cards.SuggestionError as exc:
                raise HTTPException(status_code=422, detail=str(exc).replace("suggest_task: ", ""))
        if "project_id" in body.model_fields_set:
            project_id = body.project_id or None

    claimed = await _cards.claim_for_start(suggestion_id, user_id=user_id)
    if claimed is None:                            # a second click won
        raise HTTPException(status_code=409, detail="This suggestion is no longer open.")
    try:
        accepted = await submit_chat(db, user_id=user_id, session_id=auth["session_id"], message=prompt, conversation_id=None, project_id=project_id)
    except ChatRejected as rejected:
        await _cards.release_claim(suggestion_id, user_id=user_id)
        raise HTTPException(status_code=rejected.status_code, detail=rejected.detail)
    except BaseException:
        await _cards.release_claim(suggestion_id, user_id=user_id)
        raise
    await _cards.started(suggestion_id, conversation_id=accepted["conversation_id"], execution_id=accepted.get("execution_id"))
    await _name_from_card(user_id, accepted["conversation_id"], offered["title"])
    card = await _cards.get(suggestion_id, user_id=user_id) or claimed
    await _cards.announce_resolved(user_id, card, outcome="started")
    return StartedTask(suggestion=TaskSuggestionCard(**card), conversation_id=accepted["conversation_id"], execution_id=accepted["execution_id"],
                       status=accepted.get("status", "accepted"), execution_mode=accepted.get("execution_mode"),
                       user_message_id=accepted.get("user_message_id"))
