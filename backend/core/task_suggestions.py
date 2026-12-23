# core/task_suggestions.py
"""
Suggest a task (2026-12-06, slice 1 of the project-manager plan): the model offers a piece of work as a card; the user decides.

    suggest_task            the model writes a title, a one-line reason and the whole first message of a new chat (tools/default/task_suggestion_tools.py)
    withdraw_task_suggestion  the model takes back an offer that went stale (it can withdraw only its own chat's, only while open)
    GET /task-suggestions   the cards (api/task_suggestions.py); POST .../start makes a new chat from one; POST .../dismiss declines it

The model flags work that is out of scope for the current change, the user clicks to start
it in a new session, and the current turn carries on. Nothing here starts work on its own: only the user's click does (the click is
the consent, so the started chat runs under the user's usual approval settings, not wider ones).

A card is a row (``TaskSuggestion``). What was offered also goes on the conversation record (a ``gate`` event, gate "suggestion", which the
history shows as a row of type ``suggestion``), so a rewind that cuts the offer withdraws the card, and undoing that rewind opens it again.
The user's own start or dismiss is never undone by a rewind.

Limits that cannot be talked around (config/settings.py): a few offers per run, a few open cards per chat, an overall cap per user, an
identical open offer is not repeated, a card nobody acted on expires, and a resolved card is deleted after a while.

"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import delete, func, select, update

import config.settings as _settings
from core.db.models import TaskSuggestion
from core.db.session import AsyncSessionLocal

logger = logging.getLogger(__name__)

OPEN, STARTED, DISMISSED, WITHDRAWN, EXPIRED = "open", "started", "dismissed", "withdrawn", "expired"
STATUSES = (OPEN, STARTED, DISMISSED, WITHDRAWN, EXPIRED)
BY_USER, BY_MODEL, BY_REWIND, BY_EXPIRY = "user", "model", "rewind", "expired"

GATE = "suggestion"                      # the record event's gate name; the history row's type
FEED_SUGGESTED = "task.suggested"        # the app-wide event feed (/events/stream)
FEED_RESOLVED = "task.suggestion_resolved"
STREAM_FRAME = "task_suggested"          # the chat stream's frame

MAX_LIST = 200
_WS = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n{3,}")


class SuggestionError(Exception):
    """A suggestion the tool or the API cannot accept; ``reason`` is a short code, the text says what to change."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


# -- what the model writes -------------------------------------------------------------------------------------------

def _printable(text: str, keep_newlines: bool) -> str:
    keep = "\n\t" if keep_newlines else ""
    return "".join(ch for ch in text if ch.isprintable() or ch in keep)


def one_line(value: Any) -> str:
    """A single line: control characters removed, whitespace collapsed."""
    raw = ("" if value is None else str(value)).replace("\t", " ").replace("\r", " ").replace("\n", " ")
    return " ".join(_printable(raw, keep_newlines=False).split())


def normalise(title: Any, description: Any, prompt: Any) -> Tuple[str, str, str]:
    """(title, description, prompt) cleaned and checked. Raises SuggestionError naming what is wrong and the limit."""
    t = one_line(title)
    d = one_line(description)
    p = _printable("" if prompt is None else str(prompt).replace("\r\n", "\n").replace("\r", "\n"), keep_newlines=True)
    p = _BLANKS.sub("\n\n", "\n".join(_WS.sub(" ", line).rstrip() for line in p.split("\n"))).strip()
    if not t:
        raise SuggestionError("title_required", "suggest_task: 'title' is empty. Give the task a short title.")
    if len(t) > _settings.TASK_SUGGESTION_TITLE_MAX:
        raise SuggestionError("title_too_long", f"suggest_task: 'title' is {len(t)} characters; the limit is {_settings.TASK_SUGGESTION_TITLE_MAX}. Shorten it.")
    if not p:
        raise SuggestionError("prompt_required", "suggest_task: 'prompt' is empty. Write the whole first message of the new chat.")
    if len(p) > _settings.TASK_SUGGESTION_PROMPT_MAX:
        raise SuggestionError("prompt_too_long", f"suggest_task: 'prompt' is {len(p)} characters; the limit is {_settings.TASK_SUGGESTION_PROMPT_MAX}. "
                                                 "Shorten it, or point to a file that holds the details.")
    if len(d) > _settings.TASK_SUGGESTION_DESCRIPTION_MAX:
        raise SuggestionError("description_too_long", f"suggest_task: 'description' is {len(d)} characters; the limit is {_settings.TASK_SUGGESTION_DESCRIPTION_MAX}.")
    return t, d, p


def fingerprint(title: str, prompt: str) -> str:
    """The same offer written again (case and spacing aside) has the same fingerprint."""
    text = " ".join(f"{title}\n{prompt}".lower().split())
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


# -- the row as the API and the events show it ------------------------------------------------------------------------

def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def as_dict(row: TaskSuggestion, *, with_prompt: bool = True) -> Dict[str, Any]:
    out = {
        "id": row.id, "conversation_id": row.conversation_id, "execution_id": row.execution_id, "project_id": row.project_id,
        "title": row.title, "description": row.description or "", "status": row.status,
        "created_at": _iso(row.created_at), "resolved_at": _iso(row.resolved_at), "resolved_by": row.resolved_by,
        "resolution_note": row.resolution_note,
        "started_conversation_id": row.started_conversation_id, "started_execution_id": row.started_execution_id,
    }
    if with_prompt:
        out["prompt"] = row.prompt
    return out


def _now() -> datetime:
    return datetime.now(timezone.utc)


# -- housekeeping ------------------------------------------------------------------------------------------------------

async def sweep(db, user_id: str) -> int:
    """Expire the open cards nobody acted on and delete the resolved ones that are old. Returns the number of cards touched."""
    now = _now()
    expire_before = now - timedelta(days=_settings.TASK_SUGGESTION_OPEN_DAYS)
    delete_before = now - timedelta(days=_settings.TASK_SUGGESTIONS_KEEP_DAYS)
    expired = await db.execute(update(TaskSuggestion).where(
        TaskSuggestion.user_id == user_id, TaskSuggestion.status == OPEN, TaskSuggestion.created_at < expire_before
    ).values(status=EXPIRED, resolved_at=now, resolved_by=BY_EXPIRY, resolution_note="Nobody acted on it in time."))
    gone = await db.execute(delete(TaskSuggestion).where(
        TaskSuggestion.user_id == user_id, TaskSuggestion.status != OPEN,
        func.coalesce(TaskSuggestion.resolved_at, TaskSuggestion.created_at) < delete_before))
    await db.commit()
    return int(expired.rowcount or 0) + int(gone.rowcount or 0)


# -- the model's side ----------------------------------------------------------------------------------------------------

async def create(*, user_id: str, conversation_id: str, execution_id: Optional[str], project_id: Optional[str],
                 title: Any, description: Any, prompt: Any) -> Tuple[Dict[str, Any], bool]:
    """
    Save an offer. Returns (card, repeated): ``repeated`` is true when an identical offer of this chat is still open (that card is
    returned and nothing new is made). Raises SuggestionError for text that does not fit and for the limits.
    """
    t, d, p = normalise(title, description, prompt)
    fp = fingerprint(t, p)
    async with AsyncSessionLocal() as db:
        await sweep(db, user_id)
        same = (await db.execute(select(TaskSuggestion).where(
            TaskSuggestion.user_id == user_id, TaskSuggestion.conversation_id == conversation_id, TaskSuggestion.status == OPEN,
            TaskSuggestion.fingerprint == fp))).scalars().first()
        if same is not None:
            return as_dict(same), True
        if execution_id:
            made = (await db.execute(select(func.count(TaskSuggestion.id)).where(TaskSuggestion.execution_id == execution_id))).scalar() or 0
            if made >= _settings.TASK_SUGGESTIONS_PER_RUN:
                raise SuggestionError("per_run_limit", f"suggest_task: you have already made {made} suggestions in this run (the limit is "
                                                       f"{_settings.TASK_SUGGESTIONS_PER_RUN}). Mention the rest in your reply instead of offering them as cards.")
        in_chat = (await db.execute(select(func.count(TaskSuggestion.id)).where(
            TaskSuggestion.conversation_id == conversation_id, TaskSuggestion.status == OPEN))).scalar() or 0
        if in_chat >= _settings.TASK_SUGGESTIONS_OPEN_PER_CONVERSATION:
            raise SuggestionError("open_in_chat_limit", f"suggest_task: this chat already has {in_chat} open suggestions (the limit is "
                                                        f"{_settings.TASK_SUGGESTIONS_OPEN_PER_CONVERSATION}). Withdraw the ones that no longer apply "
                                                        "with withdraw_task_suggestion, or wait for the user to act on them.")
        for_user = (await db.execute(select(func.count(TaskSuggestion.id)).where(
            TaskSuggestion.user_id == user_id, TaskSuggestion.status == OPEN))).scalar() or 0
        if for_user >= _settings.TASK_SUGGESTIONS_OPEN_PER_USER:
            raise SuggestionError("open_for_user_limit", "suggest_task: the user already has a long list of open suggestions. Do not add more now; "
                                                         "mention the idea in your reply.")
        row = TaskSuggestion(user_id=user_id, conversation_id=conversation_id, execution_id=execution_id or None, project_id=project_id or None,
                             title=t, description=d, prompt=p, fingerprint=fp, status=OPEN)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return as_dict(row), False


async def open_in_conversation(user_id: str, conversation_id: str) -> List[Dict[str, Any]]:
    """The open cards of one chat (without their prompts): what the model sees when it must pick one to withdraw."""
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(TaskSuggestion).where(
            TaskSuggestion.user_id == user_id, TaskSuggestion.conversation_id == conversation_id, TaskSuggestion.status == OPEN
        ).order_by(TaskSuggestion.created_at).limit(MAX_LIST))).scalars().all()
    return [as_dict(r, with_prompt=False) for r in rows]


# -- changing a card's state ------------------------------------------------------------------------------------------------

async def _close(suggestion_id: str, *, user_id: str, status: str, by: str, note: Optional[str] = None,
                 conversation_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Move an OPEN card to ``status``. One conditional update, so two clicks (or a click and a withdrawal) cannot both win.
    Returns the card, or None when it is unknown, not this user's, or no longer open."""
    conditions = [TaskSuggestion.id == suggestion_id, TaskSuggestion.user_id == user_id, TaskSuggestion.status == OPEN]
    if conversation_id is not None:
        conditions.append(TaskSuggestion.conversation_id == conversation_id)
    async with AsyncSessionLocal() as db:
        done = await db.execute(update(TaskSuggestion).where(*conditions).values(
            status=status, resolved_at=_now(), resolved_by=by, resolution_note=(note or None)))
        await db.commit()
        if not done.rowcount:
            return None
        row = await db.get(TaskSuggestion, suggestion_id)
        await db.refresh(row)
        return as_dict(row)


async def dismiss(suggestion_id: str, *, user_id: str) -> Optional[Dict[str, Any]]:
    """The user declines the card."""
    return await _close(suggestion_id, user_id=user_id, status=DISMISSED, by=BY_USER)


async def withdraw(suggestion_id: str, *, user_id: str, conversation_id: str, note: Optional[str]) -> Optional[Dict[str, Any]]:
    """The model takes back one of ITS OWN chat's open cards."""
    return await _close(suggestion_id, user_id=user_id, status=WITHDRAWN, by=BY_MODEL, note=one_line(note)[:300] or None,
                        conversation_id=conversation_id)


async def claim_for_start(suggestion_id: str, *, user_id: str) -> Optional[Dict[str, Any]]:
    """The user clicked start: take the card out of ``open`` first, so a second click cannot start a second chat. None when it is not open."""
    return await _close(suggestion_id, user_id=user_id, status=STARTED, by=BY_USER)


async def started(suggestion_id: str, *, conversation_id: str, execution_id: Optional[str]) -> None:
    """Record which chat the card became."""
    async with AsyncSessionLocal() as db:
        await db.execute(update(TaskSuggestion).where(TaskSuggestion.id == suggestion_id).values(
            started_conversation_id=conversation_id, started_execution_id=execution_id))
        await db.commit()


async def release_claim(suggestion_id: str, *, user_id: str) -> None:
    """The chat could not be started (a refusal, a missing provider): the card is open again so the user can try once more."""
    async with AsyncSessionLocal() as db:
        await db.execute(update(TaskSuggestion).where(
            TaskSuggestion.id == suggestion_id, TaskSuggestion.user_id == user_id, TaskSuggestion.status == STARTED,
            TaskSuggestion.started_conversation_id.is_(None)
        ).values(status=OPEN, resolved_at=None, resolved_by=None, resolution_note=None))
        await db.commit()


# -- reading -------------------------------------------------------------------------------------------------------------------

async def get(suggestion_id: str, *, user_id: str) -> Optional[Dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        row = await db.get(TaskSuggestion, suggestion_id)
        if row is None or row.user_id != user_id:
            return None
        return as_dict(row)


async def list_for_user(user_id: str, *, status: Optional[Iterable[str]] = None, conversation_id: Optional[str] = None,
                        started_conversation_id: Optional[str] = None, project_id: Optional[str] = None,
                        limit: int = MAX_LIST) -> List[Dict[str, Any]]:
    """The user's cards, newest first. Without ``status`` only the open ones. Without a prompt (GET one for that)."""
    wanted = list(status) if status else [OPEN]
    conditions = [TaskSuggestion.user_id == user_id, TaskSuggestion.status.in_(wanted)]
    if conversation_id:
        conditions.append(TaskSuggestion.conversation_id == conversation_id)
    if started_conversation_id:
        conditions.append(TaskSuggestion.started_conversation_id == started_conversation_id)
    if project_id:
        conditions.append(TaskSuggestion.project_id == project_id)
    async with AsyncSessionLocal() as db:
        await sweep(db, user_id)
        rows = (await db.execute(select(TaskSuggestion).where(*conditions).order_by(TaskSuggestion.created_at.desc()).limit(max(1, min(limit, MAX_LIST))))).scalars().all()
    return [as_dict(r, with_prompt=False) for r in rows]


# -- rewind -------------------------------------------------------------------------------------------------------------------

async def withdraw_for_rewind(user_id: str, conversation_id: str, execution_ids: Iterable[str]) -> List[Dict[str, Any]]:
    """A rewind cut the turns of these runs: their OPEN cards are withdrawn (a card the user already started or dismissed stays as it is).
    Returns the withdrawn cards (without prompts); the caller announces them."""
    ids = [e for e in execution_ids if e]
    if not ids:
        return []
    async with AsyncSessionLocal() as db:
        found = (await db.execute(select(TaskSuggestion.id).where(
            TaskSuggestion.user_id == user_id, TaskSuggestion.conversation_id == conversation_id, TaskSuggestion.status == OPEN,
            TaskSuggestion.execution_id.in_(ids)))).scalars().all()
        if not found:
            return []
        await db.execute(update(TaskSuggestion).where(TaskSuggestion.id.in_(found)).values(
            status=WITHDRAWN, resolved_at=_now(), resolved_by=BY_REWIND, resolution_note="The conversation was rewound past this offer."))
        await db.commit()
        rows = (await db.execute(select(TaskSuggestion).where(TaskSuggestion.id.in_(found)))).scalars().all()
        return [as_dict(r, with_prompt=False) for r in rows]


async def reopen_after_undo(user_id: str, suggestion_ids: Iterable[str]) -> List[Dict[str, Any]]:
    """Undoing the rewind: the cards it withdrew are open again (only those a rewind withdrew, and untouched since). Returns them."""
    ids = [s for s in suggestion_ids if s]
    if not ids:
        return []
    async with AsyncSessionLocal() as db:
        found = (await db.execute(select(TaskSuggestion.id).where(
            TaskSuggestion.user_id == user_id, TaskSuggestion.id.in_(ids), TaskSuggestion.status == WITHDRAWN,
            TaskSuggestion.resolved_by == BY_REWIND))).scalars().all()
        if not found:
            return []
        await db.execute(update(TaskSuggestion).where(TaskSuggestion.id.in_(found)).values(
            status=OPEN, resolved_at=None, resolved_by=None, resolution_note=None))
        await db.commit()
        rows = (await db.execute(select(TaskSuggestion).where(TaskSuggestion.id.in_(found)))).scalars().all()
        return [as_dict(r, with_prompt=False) for r in rows]


async def announce_many(user_id: str, cards: Iterable[Dict[str, Any]], *, outcome: str) -> None:
    for card in cards:
        await announce_resolved(user_id, card, outcome=outcome)


# -- telling the client -----------------------------------------------------------------------------------------------------

def card_for_events(card: Dict[str, Any]) -> Dict[str, Any]:
    """What an event carries: the card without its prompt (the full text is GET /task-suggestions/{id})."""
    return {k: v for k, v in card.items() if k != "prompt"}


async def announce_offered(execution: Any, card: Dict[str, Any]) -> None:
    """The offer reaches the client three ways, none of which can fail the tool call: the chat stream's ``task_suggested`` frame, the
    app-wide feed's ``task.suggested`` and the conversation record (where the history row and the rewind find it)."""
    shown = card_for_events(card)
    try:
        from core.broker import local_broker as _broker  # noqa: PLC0415
        await _broker.get_shadow_buffer(execution.execution_id).append({"type": STREAM_FRAME, "execution_id": execution.execution_id, "suggestion": shown})
    except Exception:  # noqa: BLE001
        logger.debug("Could not put the suggestion on the chat stream", exc_info=True)
    try:
        from core.events_publisher import publish_user_event  # noqa: PLC0415
        await publish_user_event(user_id=execution.user_id, event=FEED_SUGGESTED, execution_id=execution.execution_id,
                                 summary=f"EVA suggests a task: {card['title']}", extra={
                                     "execution_mode": getattr(execution, "execution_mode", None), "conversation_id": execution.conversation_id,
                                     "suggestion": shown})
    except Exception:  # noqa: BLE001
        logger.debug("Could not publish task.suggested", exc_info=True)
    try:
        from core.record.context import record_event  # noqa: PLC0415
        await record_event(execution, "gate", {"gate": GATE, "event": "offered", "suggestion_id": card["id"], "title": card["title"],
                                               "description": card["description"], "prompt_chars": len(card.get("prompt") or "")})
    except Exception:  # noqa: BLE001
        logger.debug("Could not record the suggestion", exc_info=True)


async def announce_resolved(user_id: str, card: Dict[str, Any], *, outcome: str, execution: Any = None) -> None:
    """``task.suggestion_resolved``: the card was started, dismissed, withdrawn by the model or by a rewind, or reopened. The client takes it off
    (or puts it back). Never raises."""
    try:
        from core.events_publisher import publish_user_event  # noqa: PLC0415
        await publish_user_event(user_id=user_id, event=FEED_RESOLVED, execution_id=getattr(execution, "execution_id", None) or card.get("execution_id") or "",
                                 summary={"started": "A suggested task was started.", "dismissed": "A suggested task was dismissed.",
                                          "withdrawn": "A suggested task was withdrawn.", "reopened": "A suggested task is open again."}.get(outcome, "A suggested task changed."),
                                 extra={"conversation_id": card.get("conversation_id"), "suggestion": card_for_events(card), "outcome": outcome})
    except Exception:  # noqa: BLE001
        logger.debug("Could not publish task.suggestion_resolved", exc_info=True)
