import asyncio
import json
import shutil
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from logging import getLogger
from typing import Any, Dict, List, Optional
from pydantic import BaseModel
from sqlalchemy import select
from api.schemas.responses import (
    ConversationResponse,
    MessageResponse,
    PaginatedMessagesResponse,
    DeleteConversationResponse,
    DeleteAllConversationsResponse,
    DeletePreviewResponse,
    LibraryFileResponse,
)
from api.schemas.requests import DeleteConversationRequest

from core.db.session import AsyncSessionLocal
from core.db.models import Conversation, AgentMemoryEntry
from core.record import view as _record_view
from core.db import repository as DBRepoModule
from core.db.repository import AttachmentRepo, ConversationAttachmentRepo, ExecutionMetricsRepo
from core.auth.dependencies import get_current_auth
from core.files.parser import INLINE_TOKEN_THRESHOLD
from utils.blob_store import read_file_blob
from utils.workspace import (
    get_conversation_dir,
    get_project_dir,
    get_user_root,
    move_conversation_workspace_to_project,
)

router = APIRouter()
logger = getLogger(__name__)


class TruncateMessagesResponse(BaseModel):
    deleted: int


class RewindPreviewResponse(BaseModel):
    """What a rewind to a message would restore and what it could not (TR-09). Nothing is changed by asking."""
    from_message_id: Optional[str] = None
    from_seq: Optional[int] = None
    has_changes: bool = False                       # false: nothing to restore, so the dialog offers the plain rewind only
    files: List[Dict[str, Any]] = []                # {path, action: restore|delete|mkdir, conflict, tool}
    conflicts: List[str] = []                       # paths somebody else changed since EVA last wrote them
    unchanged_files: int = 0
    not_restored: List[Dict[str, Any]] = []         # {path, reason, reason_text, tool}: protected, too large, ...
    restore_points_missing: int = 0                 # files whose restore point was dropped by the size limits
    entities: List[Dict[str, Any]] = []             # {line, tool, effect_id}: daemons, agents, wakeups, ... that would be undone
    cannot_undo: List[str] = []                     # neutral lines: emails sent, git commits, ...
    shell_commands: List[Dict[str, Any]] = []
    scan_incomplete: bool = False
    memory_facts: List[Dict[str, Any]] = []         # {id, scope, text}: facts learned in the turns that would be removed
    memory_choice: str = "ask"                      # the user's standing choice: ask | delete | keep
    memory_choice_required: bool = False            # facts exist and the choice is "ask": the dialog must ask
    modes: List[str] = ["conversation_and_changes", "conversation_only", "changes_only"]
    last_rewind: Dict[str, Any] = {}                # {can_undo, mode, ...} of the last rewind of this conversation


class RewindRequest(BaseModel):
    to_message_id: str
    mode: str = "conversation_and_changes"
    confirm: bool = False                           # must be true: the dialog's confirmation (nothing is touched without it)
    skip_paths: List[str] = []                      # conflicts the user chose not to overwrite
    memory_facts: Optional[str] = None              # "delete" | "keep" (needed when the conversation is cut and facts were learned)
    remember_memory_choice: bool = False            # "always do this": saved as the user's setting


class RewindResponse(BaseModel):
    mode: str
    from_message_id: str
    messages_removed: int = 0
    stopped_executions: int = 0
    restore_id: Optional[str] = None
    files: List[Dict[str, Any]] = []
    entities: List[Dict[str, Any]] = []
    not_restored: List[Dict[str, Any]] = []
    conflicts_skipped: List[str] = []
    memory_facts: Dict[str, Any] = {}
    suggestions_withdrawn: int = 0                  # task cards (suggest a task) offered in the removed turns, now withdrawn
    conversation_empty: bool = False
    can_undo: bool = True


class UndoRewindResponse(BaseModel):
    undone: bool
    mode: Optional[str] = None
    files: List[Dict[str, Any]] = []
    entities: List[Dict[str, Any]] = []
    memory_facts_restored: int = 0
    suggestions_reopened: int = 0                   # task cards the rewind had withdrawn, open again


class ForkRequest(BaseModel):
    from_message_id: str
    include_turn: bool = True                       # false: fork from BEFORE the turn that holds the message
    title: Optional[str] = None


class ForkResponse(BaseModel):
    conversation_id: str
    title: Optional[str] = None
    project_id: Optional[str] = None
    forked_from_conversation_id: str
    forked_from_message_id: str
    records: int = 0
    # A conversation with no project gets a one-time copy of its scratch folder, as it was at the fork point; what was copied,
    # rolled back or left out is here (empty for a project conversation, which shares the project's folder).
    files: Dict[str, Any] = {}


class SummarizeFromRequest(BaseModel):
    from_message_id: str


class SummarizeFromResponse(BaseModel):
    summary: str
    from_message_id: str
    records: int
    row_id: Optional[str] = None                    # the id of the new `summary` row (it is in the message list from now on)
    row: Optional[MessageResponse] = None           # that row, to show without a reload


class PromoteConversationResponse(BaseModel):
    conversation_id: str
    project_id: str
    scenario: str  # "attach" | "files"
    # "attach" scenario fields
    already_attached: Optional[bool] = None
    workspace_moved: Optional[bool] = None
    files_moved: Optional[int] = None                       # files put into the project's folder
    moved: Optional[List[str]] = None                       # their names there (a folder ends with "/"), at most 200
    renamed: Optional[List[Dict[str, str]]] = None          # {"from", "to"}: a name that was taken, nothing was overwritten
    left: Optional[List[Dict[str, str]]] = None             # {"name", "why"}: what was not put into the project's folder
    # "files" scenario fields
    promoted: Optional[List[str]] = None
    errors: Optional[List[Dict[str, str]]] = None


class UnlinkAttachmentResponse(BaseModel):
    status: str
    unlinked_ca_id: str


# ---------------------------------------------------------------------------
# Export schemas (Wave 2.2)
# ---------------------------------------------------------------------------

class ConversationExportMessage(BaseModel):
    id: str
    role: str                          # user | assistant | tool | system
    type: Optional[str] = None         # text | tool_call | tool_result | error | …
    content: Optional[str] = None      # None for tool_call turns
    tool_name: Optional[str] = None    # set for role=tool or type=tool_call
    reasoning: Optional[str] = None
    created_at: Optional[str] = None


class ConversationExportResponse(BaseModel):
    conversation_id: str
    title: Optional[str] = None
    created_at: Optional[str] = None
    exported_at: str
    message_count: int
    messages: List[ConversationExportMessage]


class ConversationUpdate(BaseModel):
    # B-015: title update (kept optional so system_prompt can be patched alone)
    title: Optional[str] = None
    # B-054: per-conversation system prompt
    system_prompt: Optional[str] = None

# Keep old name as alias for backward compat
ConversationTitleUpdate = ConversationUpdate

# ----------------------------
# Async DB dependency
# ----------------------------
async def get_db():
    async with AsyncSessionLocal() as db:
        yield db

# ============================
# Update Conversation (B-015 / B-054)
# ============================
@router.patch("/conversations/{conversation_id}", response_model=ConversationResponse)
async def update_conversation(
    conversation_id: str,
    body: ConversationUpdate,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    user_id = auth["user_id"]
    logger.info(f"Updating conversation={conversation_id} user={user_id}")

    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")

    updated = await DBRepoModule.DBRepo.update_conversation(db, conversation_id, body)
    return updated

# ============================
# List Conversations
# ============================
@router.get("/conversations", response_model=List[ConversationResponse])
async def list_conversations(
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    user_id = auth["user_id"]
    logger.info(f"Fetching conversations for user={user_id}")
    convos = await DBRepoModule.DBRepo.list_conversations_for_user(db, user_id)
    return convos

# ============================
# Get Specific Conversation
# ============================
@router.get("/conversations/{conversation_id}", response_model=ConversationResponse)
async def get_conversation(
    conversation_id: str,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    user_id = auth["user_id"]
    logger.info(f"Fetching conversation {conversation_id} for user={user_id}")

    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        logger.warning(f"Conversation not found or unauthorized: {conversation_id} user={user_id}")
        raise HTTPException(status_code=404, detail="Conversation not found")
    return convo

# ============================
# List Messages for a Conversation (B-013: cursor-based pagination)
# ============================
@router.get("/conversations/{conversation_id}/messages", response_model=PaginatedMessagesResponse)
async def list_messages(
    conversation_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    before: Optional[str] = Query(default=None, description="Message ID cursor — return messages older than this"),
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    user_id = auth["user_id"]
    logger.info(f"Fetching messages for conversation={conversation_id} user={user_id} limit={limit} before={before}")

    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        logger.warning(f"Unauthorized messages list: convo={conversation_id} user={user_id}")
        raise HTTPException(status_code=404, detail="Conversation not found")

    ref = _record_ref(convo)
    if _record_exists(ref):
        msgs, has_more, next_cursor = _record_view.list_messages(ref, limit=limit, before_id=before)
    else:                                   # no record: nothing has been said in it yet
        msgs, has_more, next_cursor = [], False, None
    return PaginatedMessagesResponse(messages=msgs, has_more=has_more, next_cursor=next_cursor)


# ============================
# Truncate Messages From a Point (edit / retry)
# ============================
@router.delete("/conversations/{conversation_id}/messages", response_model=TruncateMessagesResponse)
async def truncate_messages(
    conversation_id: str,
    from_message_id: str = Query(..., description="Delete this message and all that follow it"),
    undo_changes: bool = Query(False, description="Also put back the files and other changes the removed turns made (default: leave them)"),
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """Delete from_message_id and every subsequent message in the conversation.
    Used by the frontend edit/retry flow to keep the DB in sync with the UI truncation."""
    user_id = auth["user_id"]
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    ref = _record_ref(convo)
    if _record_exists(ref):
        # TR-07: a revert on the record, whole turns only (an id that is not a user message snaps to the start of its turn).
        # TR-08: the same cut as a rewind to "conversation only" (changes stay; the model is told what is still in place), or,
        # when the user asked for it, also putting the changes back.
        from core.restore import rewind as _rewind  # noqa: PLC0415
        try:
            out = await _rewind.rewind(ref, user_id=user_id, to_message_id=from_message_id,
                                       mode=_rewind.MODE_BOTH if undo_changes else _rewind.MODE_CONVERSATION,
                                       memory_choice="keep")
        except _rewind.RewindError as exc:
            if exc.code == "message_not_found":
                return {"deleted": 0}                  # as before: an id that is not a live message cuts nothing
            raise _rewind_http_error(exc)
        count = out["messages_removed"]
    else:
        count = 0                                      # no record: there is nothing to cut
    logger.info(f"Truncated {count} messages from convo={conversation_id} at msg={from_message_id}")
    return {"deleted": count}


# ============================
# Rewind preview (TR-09): what restoring to a message would do. Read only.
# ============================
@router.get("/conversations/{conversation_id}/rewind-preview", response_model=RewindPreviewResponse)
async def rewind_preview(
    conversation_id: str,
    to: str = Query(..., description="Rewind to before the turn that holds this message"),
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """The lists the rewind dialog shows: the files and other changes that would be put back, the conflicts, what cannot be
    restored and what cannot be undone. Changes nothing."""
    user_id = auth["user_id"]
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    ref = _record_ref(convo)
    if not _record_exists(ref):
        return RewindPreviewResponse()
    from core.restore import service as _restore_service  # noqa: PLC0415
    start = await asyncio.to_thread(_restore_service.turn_start_of, ref, to)
    if start is None:
        raise HTTPException(status_code=404, detail="Message not found")
    data = await asyncio.to_thread(_restore_service.preview, ref, int(start["seq"]))
    from core.restore import memory_facts as _memory_facts  # noqa: PLC0415
    from core.restore import rewind as _rewind  # noqa: PLC0415
    facts = await _memory_facts.facts_for(ref, int(start["seq"]), user_id=user_id)
    setting = _memory_facts.current_setting(user_id)
    state = await asyncio.to_thread(_rewind.rewind_state, ref)
    return RewindPreviewResponse(
        from_message_id=start["id"], **data,
        memory_facts=[{"id": f["id"], "scope": f["scope"], "text": f["text"]} for f in facts],
        memory_choice=setting, memory_choice_required=bool(facts) and setting == "ask", last_rewind=state)


def _rewind_http_error(exc) -> HTTPException:
    status = {"message_not_found": 404, "nothing_to_undo": 404, "too_late": 409, "busy": 409,
              "memory_choice_required": 409}.get(getattr(exc, "code", ""), 422)
    return HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message})


async def _owned_convo_with_record(conversation_id: str, user_id: str, db):
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    ref = _record_ref(convo)
    if not _record_exists(ref):
        raise HTTPException(status_code=409, detail="This conversation has no record to change (nothing has been said in it, or it could not be converted).")
    return convo, ref


async def _remember_memory_choice(db, user_id: str, choice: str) -> None:
    """"Always do this": keep the answer as the user's standing choice (settings can change it back)."""
    from config.settings import get_user_session  # noqa: PLC0415
    prefs = await DBRepoModule.DBRepo.get_user_preferences(db, user_id)
    if prefs is not None:
        prefs.memory_fact_rewind_choice = choice
        await db.commit()
    session = get_user_session(user_id)
    if isinstance(session, dict) and session.get("provider") is not None:
        session["memory_fact_rewind_choice"] = choice


# ============================
# Rewind (TR-08): go back to before a turn, with the changes, without them, or only the changes
# ============================
@router.post("/conversations/{conversation_id}/rewind", response_model=RewindResponse)
async def rewind_conversation(
    conversation_id: str,
    body: RewindRequest,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """Rewind to before the turn that holds ``to_message_id``. ``mode`` is conversation_and_changes (default),
    conversation_only or changes_only. Nothing happens unless ``confirm`` is true: the dialog's confirmation."""
    user_id = auth["user_id"]
    convo, ref = await _owned_convo_with_record(conversation_id, user_id, db)
    if not body.confirm:
        raise HTTPException(status_code=422, detail={"code": "confirmation_required",
                                                     "message": "confirm must be true; ask the user first (see rewind-preview)"})
    from core.restore import rewind as _rewind  # noqa: PLC0415
    try:
        out = await _rewind.rewind(ref, user_id=user_id, to_message_id=body.to_message_id, mode=body.mode,
                                   skip_paths=body.skip_paths, memory_choice=body.memory_facts)
    except _rewind.RewindError as exc:
        raise _rewind_http_error(exc)
    if body.remember_memory_choice and body.memory_facts in ("delete", "keep"):
        await _remember_memory_choice(db, user_id, body.memory_facts)
    if out.get("conversation_empty"):
        # The first turn went: the title was made from it, so it is made again with the next first message.
        convo.title = None
        await db.commit()
    logger.info("Rewound convo=%s mode=%s removed=%s", conversation_id, body.mode, out.get("messages_removed"))
    return out


@router.post("/conversations/{conversation_id}/rewind/undo", response_model=UndoRewindResponse)
async def undo_rewind(conversation_id: str, auth=Depends(get_current_auth), db=Depends(get_db)):
    """Undo the last rewind. Possible until the next message is sent in the conversation."""
    user_id = auth["user_id"]
    convo, ref = await _owned_convo_with_record(conversation_id, user_id, db)
    from core.restore import rewind as _rewind  # noqa: PLC0415
    try:
        out = await _rewind.undo_rewind(ref, user_id=user_id)
    except _rewind.RewindError as exc:
        raise _rewind_http_error(exc)
    return out


@router.get("/conversations/{conversation_id}/rewind/state")
async def rewind_state(conversation_id: str, auth=Depends(get_current_auth), db=Depends(get_db)):
    """Whether the last rewind can still be undone (for the Undo button)."""
    user_id = auth["user_id"]
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    ref = _record_ref(convo)
    if not _record_exists(ref):
        return {"can_undo": False}
    from core.restore import rewind as _rewind  # noqa: PLC0415
    return await asyncio.to_thread(_rewind.rewind_state, ref)


# ============================
# Fork (TR-08): a new conversation that starts as a copy of this one up to a message
# ============================
@router.post("/conversations/{conversation_id}/fork", response_model=ForkResponse)
async def fork_conversation(
    conversation_id: str,
    body: ForkRequest,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """Copy the conversation up to (and including) the turn of ``from_message_id`` into a new conversation in the same project,
    with the same system prompt and the attachment links up to that point. Settings (provider, model, ...) are the user's
    session. Restore points are not copied: the fork never undoes what the parent did."""
    user_id = auth["user_id"]
    convo, ref = await _owned_convo_with_record(conversation_id, user_id, db)
    from core.execution import execution_registry  # noqa: PLC0415
    from core.execution.models import ExecutionStatus  # noqa: PLC0415
    latest = execution_registry.get_latest(conversation_id)
    if latest is not None and latest.status == ExecutionStatus.RUNNING:
        raise HTTPException(status_code=409, detail={"code": "busy", "message": "A response is in progress; wait for it or stop it first."})
    from core.record import fork as _fork  # noqa: PLC0415
    try:
        point = await asyncio.to_thread(_fork.fork_point, ref, body.from_message_id, body.include_turn)
    except _fork.ForkError as exc:
        raise HTTPException(status_code=404 if exc.code == "message_not_found" else 422,
                            detail={"code": exc.code, "message": exc.message})
    title = body.title or (f"{convo.title} (fork)" if getattr(convo, "title", None) else None)
    new = await DBRepoModule.DBRepo.create_conversation(db, user_id=user_id, title=title, project_id=getattr(convo, "project_id", None))
    try:
        new.system_prompt = getattr(convo, "system_prompt", None)
        await db.commit()
        copied = await asyncio.to_thread(
            _fork.copy_record, ref, user_id, new.id, getattr(convo, "project_id", None), point["cut_seq"],
            {"conversation_id": conversation_id, "message_id": body.from_message_id, "cut_seq": point["cut_seq"]})
        files: Dict[str, Any] = {}
        if not getattr(convo, "project_id", None):
            from config.settings import get_user_session  # noqa: PLC0415
            from core.record import fork_files as _fork_files  # noqa: PLC0415
            files = await asyncio.to_thread(
                _fork_files.copy_scratch_folder, ref, user_id=user_id, new_conversation_id=new.id,
                next_turn_seq=point["next_turn_seq"],
                user_patterns=list((get_user_session(user_id) or {}).get("protected_paths") or []))
        for ca in await ConversationAttachmentRepo.list_for_conversation(db, conversation_id):
            if ca.message_id and ca.message_id not in copied["live_ids"]:
                continue
            await ConversationAttachmentRepo.create(
                db, new.id, user_id, ca.attachment_type, attachment_id=ca.attachment_id,
                ref_conversation_id=ca.ref_conversation_id, ref_execution_id=ca.ref_execution_id, message_id=ca.message_id,
                rag_indexed=ca.rag_indexed, rag_job_id=ca.rag_job_id)
    except BaseException:
        from core.record import layout as _layout  # noqa: PLC0415
        await asyncio.to_thread(_layout.delete_conversation, user_id, new.id)
        from utils.workspace import delete_conversation_workspace as _del_ws  # noqa: PLC0415
        await asyncio.to_thread(_del_ws, user_id, new.id)
        await db.delete(new)
        await db.commit()
        raise
    logger.info("Forked convo=%s into %s at msg=%s", conversation_id, new.id, body.from_message_id)
    return ForkResponse(conversation_id=new.id, title=new.title, project_id=getattr(new, "project_id", None),
                        forked_from_conversation_id=conversation_id, forked_from_message_id=body.from_message_id,
                        records=copied["records"], files=files)


# ============================
# Summarize from here (TR-08)
# ============================
@router.post("/conversations/{conversation_id}/summarize-from", response_model=SummarizeFromResponse)
async def summarize_from(conversation_id: str, body: SummarizeFromRequest, auth=Depends(get_current_auth), db=Depends(get_db)):
    """Replace what the model reads of the conversation from this message on by one summary (the messages stay visible)."""
    user_id = auth["user_id"]
    convo, ref = await _owned_convo_with_record(conversation_id, user_id, db)
    from config.settings import get_user_session  # noqa: PLC0415
    from core.record import summarize_from as _sf  # noqa: PLC0415
    try:
        out = await _sf.summarize_from(ref, user_id=user_id, from_message_id=body.from_message_id, session=get_user_session(user_id))
    except _sf.SummarizeError as exc:
        raise HTTPException(status_code=404 if exc.code == "message_not_found" else 422,
                            detail={"code": exc.code, "message": exc.message})
    except Exception as exc:
        logger.warning("Summarize from here failed", exc_info=True)
        raise HTTPException(status_code=502, detail={"code": "summary_failed", "message": f"The summary could not be written: {exc}"})
    return out


# ============================
# Get a Specific Message
# ============================
@router.get("/conversations/{conversation_id}/messages/{message_id}", response_model=MessageResponse)
async def get_message(
    conversation_id: str,
    message_id: str,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    user_id = auth["user_id"]
    logger.info(f"Fetching message={message_id} for convo={conversation_id} user={user_id}")

    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        logger.warning(f"Unauthorized get_message: convo={conversation_id} user={user_id}")
        raise HTTPException(status_code=404, detail="Conversation not found")

    ref = _record_ref(convo)
    msg = _record_view.get_message(ref, message_id) if _record_exists(ref) else None
    if not msg:
        logger.warning(f"Message not found: {message_id}")
        raise HTTPException(status_code=404, detail="Message not found")

    return msg

# ============================
# Export Conversation (Wave 2.2)
# ============================

# Role → display label for Markdown / text formats
_ROLE_LABEL: Dict[str, str] = {
    "user":      "🧑 User",
    "assistant": "🤖 Assistant",
    "tool":      "🔧 Tool Result",
    "system":    "⚙️  System",
}


@router.get("/conversations/{conversation_id}/export", response_model=ConversationExportResponse)
async def export_conversation(
    conversation_id: str,
    format: str = Query(default="json", pattern="^(json|markdown|text)$"),
    include_tool_calls: bool = Query(
        default=True,
        description="When True, include tool-call and tool-result turns in the export",
    ),
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """
    Export all messages in a conversation.

    - ``?format=json``      (default) — structured JSON with full metadata including
                            tool calls, tool results, and reasoning turns
    - ``?format=markdown``  — human-readable Markdown; role headers distinguish
                            user / assistant / tool / system turns
    - ``?format=text``      — plain UTF-8 text, one turn per block; easiest to
                            copy-paste into other tools

    ``?include_tool_calls=false`` strips tool_call / tool_result turns from all
    formats, producing a cleaner human-readable transcript.

    Ownership is enforced: only the conversation owner may export.
    """
    user_id = auth["user_id"]
    logger.info(
        f"Exporting conversation={conversation_id} format={format} "
        f"include_tool_calls={include_tool_calls} user={user_id}"
    )

    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Fetch ALL messages — full export, no pagination cap.
    ref = _record_ref(convo)
    if _record_exists(ref):
        messages = _record_view.all_messages(ref, with_notices=True)   # oldest first, live messages only (plans, approvals and errors too)
    else:                                                      # no record: an empty conversation
        messages = []

    # Optionally strip tool-call / tool-result turns
    if not include_tool_calls:
        messages = [
            m for m in messages
            if m.type not in ("tool_call", "tool_result") and m.role != "tool"
        ]

    exported_at = datetime.now(timezone.utc).isoformat()
    title = getattr(convo, "title", None) or conversation_id

    # ── JSON ──────────────────────────────────────────────────────────────────
    if format == "json":
        export_msgs = [
            ConversationExportMessage(
                id=str(m.id),
                role=m.role,
                type=m.type,
                # tool_call assistant turns have content=None — surface that cleanly
                content=m.content,
                tool_name=m.tool_name,
                reasoning=m.reasoning or None,
                created_at=m.created_at.isoformat() if m.created_at else None,
            )
            for m in messages
        ]
        return ConversationExportResponse(
            conversation_id=conversation_id,
            title=title if title != conversation_id else None,
            created_at=convo.created_at.isoformat() if convo.created_at else None,
            exported_at=exported_at,
            message_count=len(export_msgs),
            messages=export_msgs,
        )

    # ── Markdown ──────────────────────────────────────────────────────────────
    if format == "markdown":
        lines: List[str] = [
            f"# Conversation: {title}",
            "",
            f"**ID:** `{conversation_id}`  ",
            f"**Exported:** {exported_at}  ",
            f"**Turns:** {len(messages)}",
            "",
            "---",
            "",
        ]
        for msg in messages:
            role_label = _ROLE_LABEL.get(msg.role, f"### {msg.role.title()}")
            lines.append(f"### {role_label}")

            if msg.created_at:
                lines.append(f"*{msg.created_at.isoformat()}*")
            lines.append("")

            if msg.type == "tool_call" and not msg.content:
                # Assistant decided to call a tool — show the intent clearly
                lines.append(f"*[Calling tool: **{msg.tool_name or 'unknown'}**]*")
            elif msg.role == "tool":
                # Tool result — show tool name and content
                if msg.tool_name:
                    lines.append(f"*Result from **{msg.tool_name}**:*")
                    lines.append("")
                lines.append(f"```\n{(msg.content or '').strip()}\n```")
            else:
                lines.append((msg.content or "").strip())

            if msg.reasoning:
                lines.append("")
                lines.append(f"> 💭 **Reasoning:** {msg.reasoning.strip()}")

            lines.append("")
            lines.append("---")
            lines.append("")

        md_text = "\n".join(lines)
        safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in title)[:40]
        filename = f"conversation-{safe_title}.md"
        return Response(
            content=md_text,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ── Plain text ────────────────────────────────────────────────────────────
    # format == "text"
    text_lines: List[str] = [
        f"CONVERSATION EXPORT",
        f"ID:       {conversation_id}",
        f"Title:    {title}",
        f"Exported: {exported_at}",
        f"Turns:    {len(messages)}",
        "",
        "=" * 60,
        "",
    ]
    for msg in messages:
        role_label = _ROLE_LABEL.get(msg.role, msg.role.upper()).replace("🧑 ", "").replace("🤖 ", "").replace("🔧 ", "").replace("⚙️  ", "")
        text_lines.append(f"[{role_label.upper()}]")
        if msg.type == "tool_call" and not msg.content:
            text_lines.append(f"(Calling tool: {msg.tool_name or 'unknown'})")
        else:
            text_lines.append((msg.content or "").strip())
        if msg.reasoning:
            text_lines.append(f"\n  Reasoning: {msg.reasoning.strip()}")
        text_lines.append("")
        text_lines.append("-" * 40)
        text_lines.append("")

    txt = "\n".join(text_lines)
    safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in title)[:40]
    filename = f"conversation-{safe_title}.txt"
    return Response(
        content=txt,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ============================
# Delete all Conversations for a User
# ============================
def _delete_preview(conversation_id: Optional[str], files, user_id: str) -> DeletePreviewResponse:
    from core.files.attachment_cleanup import current_choice  # noqa: PLC0415
    removable = [f for f in files if not f.shared]
    return DeletePreviewResponse(
        conversation_id=conversation_id,
        files=[LibraryFileResponse(**f.as_dict()) for f in files],
        removable_count=len(removable),
        removable_bytes=sum(f.size_bytes or 0 for f in removable),
        shared_count=len(files) - len(removable),
        attachment_delete_choice=current_choice(user_id),
    )


@router.get("/conversations/all/delete-preview", response_model=DeletePreviewResponse)
async def delete_all_preview(auth=Depends(get_current_auth), db=Depends(get_db)):
    """
    DB-05: for the "delete all conversations" dialog: every library file that any of the user's conversations links to.
    Deleting everything leaves none of them used, so all are removable. Declared before the per-conversation route so that
    "all" is not read as a conversation id.
    """
    from core.files.attachment_cleanup import library_files_of  # noqa: PLC0415
    user_id = auth["user_id"]
    return _delete_preview(None, await library_files_of(db, user_id, None), user_id)


@router.get("/conversations/{conversation_id}/delete-preview", response_model=DeletePreviewResponse)
async def delete_conversation_preview(conversation_id: str, auth=Depends(get_current_auth), db=Depends(get_db)):
    """
    DB-05: for the delete dialog: the library files this conversation links to, and which of them only it uses (removable)
    or another conversation also uses (shared: kept whatever is chosen). Also returns the user's standing choice.
    """
    from core.files.attachment_cleanup import library_files_of  # noqa: PLC0415
    user_id = auth["user_id"]
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    out = _delete_preview(conversation_id, await library_files_of(db, user_id, [conversation_id]), user_id)
    out.children = await _children_plan(user_id, conversation_id)
    return out


async def _children_plan(user_id: str, conversation_id: str):
    """P-29: the plan for removing every chat started from this one (with everything below each), or None when it has none."""
    from core import children as _children  # noqa: PLC0415
    try:
        nodes = await _children.family(user_id, conversation_id)
        if not nodes:
            return None
        return await _children.build_plan(user_id, conversation_id, [n.id for n in nodes.values() if n.depth == 1],
                                          "deleted together with the chat they were started from", nodes=nodes)
    except Exception as _e:  # noqa: BLE001 -- the dialog still works without the children section
        logger.warning(f"Could not work out the children of conversation={conversation_id}: {_e}")
        return None


@router.delete("/conversations", response_model=DeleteAllConversationsResponse)
async def delete_all_conversations(
    body: Optional[DeleteConversationRequest] = None,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
    response_model=DeleteAllConversationsResponse,
):
    from core.files.attachment_cleanup import library_files_of, files_to_remove, delete_library_files  # noqa: PLC0415
    user_id = auth["user_id"]
    logger.info(f"Deleting all conversations for user={user_id}")

    # DB-05: the library files the conversations use, worked out before their links go
    candidates = await library_files_of(db, user_id, None)

    deleted_count = await DBRepoModule.DBRepo.delete_all_conversations_for_user(db, user_id)
    logger.info(f"Deleted {deleted_count} conversations for user={user_id}")

    # TR-07: their records go with them
    try:
        from core.record.backend import get_backend as _record_backend  # noqa: PLC0415
        await asyncio.to_thread(_record_backend().delete_all_conversations, user_id)
    except Exception as _e:
        logger.warning(f"Failed to delete conversation records for user={user_id}: {_e}")

    # Remove all conversation scratch dirs in one shot (B-075)
    conv_root = get_user_root(user_id) / "conversations"
    if conv_root.exists():
        try:
            await asyncio.to_thread(shutil.rmtree, conv_root, True)       # Q-10: off the event loop
            logger.info(f"Deleted all conversation workspace dirs for user={user_id}")
        except Exception as _e:
            logger.warning(
                f"Failed to delete conversation workspace dirs for user={user_id}: {_e}"
            )
    # P-27: the chats' scratch in every project folder goes with them
    try:
        from core import scratch as _scratch  # noqa: PLC0415
        await asyncio.to_thread(_scratch.remove_all_chats, await _scratch.project_folders_of(user_id))
    except Exception as _e:  # noqa: BLE001
        logger.warning(f"Failed to delete the chats' scratch for user={user_id}: {_e}")

    # DB-05: the library files the user chose (or the standing choice) go with them
    deleted_files = await delete_library_files(
        db, user_id, files_to_remove(user_id, candidates, body.delete_attachment_ids if body else None))

    return {"deleted_conversations": deleted_count, "deleted_files": deleted_files,
            "kept_files": len(candidates) - deleted_files}

# ============================
# Delete a Specific Conversation
# ============================
@router.delete("/conversations/{conversation_id}", response_model=DeleteConversationResponse)
async def delete_conversation(
    conversation_id: str,
    body: Optional[DeleteConversationRequest] = None,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
    response_model=DeleteConversationResponse,
):
    from core.files.attachment_cleanup import library_files_of, files_to_remove, delete_library_files  # noqa: PLC0415
    user_id = auth["user_id"]
    logger.info(f"Deleting conversation={conversation_id} for user={user_id}")

    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        logger.warning(f"Conversation not found or unauthorized delete attempt: {conversation_id} user={user_id}")
        raise HTTPException(status_code=404, detail="Conversation not found")

    # P-29: its children first, when the user asked (their links to it go with it, so they are found before it goes). Worked out again
    # from scratch, as the card's answer is: the preview may be minutes old.
    children_results = None
    if body is not None and body.remove_children:
        from core import children as _children  # noqa: PLC0415
        plan = await _children_plan(user_id, conversation_id)
        if plan is not None:
            child_file_ids = {f["attachment_id"] for f in plan.get("library_files") or []}
            try:
                children_results = await _children.apply(
                    user_id, conversation_id, plan, remove_set_up=body.remove_set_up or [], keep_chats=body.keep_chats or [],
                    delete_attachment_ids=[a for a in (body.delete_attachment_ids or []) if a in child_file_ids])
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"remove_children: {exc}")

    # DB-05: the library files this conversation uses, worked out before its links go
    candidates = await library_files_of(db, user_id, [conversation_id])
    from core import scratch as _scratch  # noqa: PLC0415
    _scratch_folder = await _scratch.project_folder_of(user_id, getattr(convo, "project_id", None))       # P-27, read before the row goes

    await DBRepoModule.DBRepo.delete_conversation_and_children(db, conversation_id)
    logger.info(f"Deleted conversation={conversation_id} user={user_id}")

    # TR-07: its record goes with it
    try:
        from core.record.backend import get_backend as _record_backend  # noqa: PLC0415
        await asyncio.to_thread(_record_backend().delete_conversation, user_id, conversation_id)
    except Exception as _e:
        logger.warning(f"Failed to delete the record of conversation={conversation_id}: {_e}")

    # Remove the conversation's working folders (B-075): the standard one and every one under a project. Removing only the folder
    # the chat pointed at left the redirect stub, and any folder an earlier move had left behind.
    try:
        from utils.workspace import delete_conversation_workspace  # noqa: PLC0415
        freed = await asyncio.to_thread(delete_conversation_workspace, user_id, conversation_id)        # Q-10: off the event loop
        logger.info(f"Deleted conversation workspace: conv={conversation_id} user={user_id} bytes={freed}")
        # P-27: its scratch goes too (a project chat's is in the project's folder; a chat's own folder went whole above)
        await asyncio.to_thread(_scratch.remove_chat, user_id, conversation_id, _scratch_folder)
    except Exception as _e:
        logger.warning(f"Failed to delete the workspace of conversation={conversation_id}: {_e}")

    # DB-05: the library files only this conversation used go too when the user chose so (or the standing choice says so)
    # (a child's file already deleted above is no longer a candidate; the list is the same one)
    deleted_files = await delete_library_files(
        db, user_id, files_to_remove(user_id, candidates, body.delete_attachment_ids if body else None))

    return {"deleted_conversation_id": conversation_id, "deleted_files": deleted_files,
            "kept_files": len(candidates) - deleted_files, "children": children_results}


def _copy_into_project(src, dst) -> None:
    """One promoted file (Q-10: run in a worker thread)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


# ============================================================
# Promote Conversation → Project Workspace (B-075, redesigned)
# ============================================================
#
# Two scenarios handled by the same endpoint, selected by the ``files`` field:
#
#   Scenario 1 — Conversation attachment (files is empty or omitted):
#     • Verifies the target project exists and belongs to the user.
#     • Sets ``project_id`` on the conversation DB row.
#     • Physically moves the conversation scratch directory from
#         ~/eva_workspace/{user_id}/conversations/{conv_id}/
#       to
#         ~/eva_workspace/{user_id}/projects/{project_id}/conversations/{conv_id}/
#     • Leaves a ``.project_link`` redirect at the old location so that
#       ``get_conversation_dir()`` transparently resolves the new path for all
#       callers (journal, shell executor, git tool) without any further changes.
#
#   Scenario 2 — File promotion (files is non-empty):
#     • Copies the listed files from the conversation scratch dir to the project
#       workspace root (~/eva_workspace/{user_id}/projects/{project_id}/).
#     • The conversation's project_id is NOT changed by this operation.
#     • Path traversal is rejected.
#     • Originals are NOT deleted — this is a copy, not a move.
# ============================================================

class PromoteFilesRequest(BaseModel):
    """
    Body for POST /conversations/{id}/promote.

    ``project_id``  — target project (required for both scenarios).
    ``files``       — list of relative paths within the conversation scratch dir.
                      When empty (default) the entire conversation is attached to
                      the project (Scenario 1).  When non-empty, only the listed
                      files are copied to the project workspace (Scenario 2).
    """
    project_id: str
    files: List[str] = []   # empty → Scenario 1 (attach conversation); non-empty → Scenario 2 (file copy)


@router.post("/conversations/{conversation_id}/promote", response_model=PromoteConversationResponse)
async def promote_conversation_files(
    conversation_id: str,
    body: PromoteFilesRequest,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """
    Promote a conversation to a project workspace.

    **Scenario 1 — Attach conversation to project** (``files`` is empty):

    Sets the conversation's ``project_id`` in the database and moves its scratch
    workspace directory under the project tree.  After this call the conversation
    appears under the project in all listings and its filesystem artifacts live
    alongside other project-scoped conversations.

    **Scenario 2 — Copy specific files** (``files`` is non-empty):

    Copies the listed files from the conversation's scratch directory to the
    project workspace root.  The conversation's ``project_id`` is unchanged.
    Use this to rescue individual output files that were written to a
    conversation workspace but belong to a project.

    Path traversal attempts (``../../evil.txt``) are rejected in both scenarios.
    """
    user_id = auth["user_id"]

    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Verify the target project exists and belongs to this user
    from core.db.repository import ProjectRepo as _ProjectRepo  # noqa: PLC0415
    project = await _ProjectRepo.get(db, project_id=body.project_id, user_id=user_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # ── Scenario 1: Attach conversation to project ────────────────────────────
    if not body.files:
        if convo.project_id == body.project_id:
            # Already attached to this project — idempotent, return current state
            return {
                "conversation_id": conversation_id,
                "project_id": body.project_id,
                "scenario": "attach",
                "already_attached": True,
                "workspace_moved": False,
                "files_moved": 0,
            }

        # The files go into the project's folder, where a chat started there writes. If that folder cannot be written to (a drive
        # that is not there), nothing is changed: the chat is not moved and its files stay.
        from core.storage import chat_move  # noqa: PLC0415
        if await asyncio.to_thread(chat_move.has_files_to_move, user_id, conversation_id):
            try:
                await asyncio.to_thread(chat_move.ensure_reachable, user_id, body.project_id, project.workspace_path)
            except chat_move.FolderNotReachable:
                raise HTTPException(
                    status_code=409,
                    detail="The project's folder cannot be reached, so the chat was not moved. Its files are where they were.",
                )

        # Set project_id on the DB row
        try:
            async with AsyncSessionLocal() as write_db:
                await DBRepoModule.DBRepo.set_conversation_project_id(
                    write_db, conversation_id, body.project_id
                )
        except Exception as _db_exc:
            logger.error(
                "Promote Scenario 1: DB update failed conv=%s project=%s err=%s",
                conversation_id, body.project_id, _db_exc, exc_info=True,
            )
            raise HTTPException(
                status_code=500,
                detail=f"Failed to update conversation project link: {_db_exc}",
            )

        # P-27: the chat's scratch moves first, to the new project's scratch (the move below keeps a chat's .eva folder with the chat)
        try:
            from core import scratch as _scratch  # noqa: PLC0415
            _old_folder = await _scratch.project_folder_of(user_id, getattr(convo, "project_id", None))
            _new_folder = _scratch.project_folder(user_id, body.project_id, project.workspace_path)
            await asyncio.to_thread(_scratch.move_chat, user_id, conversation_id, _old_folder, _new_folder)
        except Exception as _sc_exc:  # noqa: BLE001 -- scratch is throwaway; the move goes on
            logger.warning("Promote Scenario 1: the chat's scratch could not be moved conv=%s err=%s", conversation_id, _sc_exc)

        # Move the workspace directory (blocking I/O — run in thread pool)
        try:
            move_result = await asyncio.to_thread(
                move_conversation_workspace_to_project,
                user_id,
                conversation_id,
                body.project_id,
                project.workspace_path,
            )
        except Exception as _fs_exc:
            logger.error(
                "Promote Scenario 1: workspace move failed conv=%s project=%s err=%s",
                conversation_id, body.project_id, _fs_exc, exc_info=True,
            )
            raise HTTPException(
                status_code=500,
                detail=f"Failed to move conversation workspace: {_fs_exc}",
            )

        # TR-09: the files moved, so the restore points that name them are pointed at where each one is now
        try:
            from core.record.backend import StreamRef as _Ref  # noqa: PLC0415
            from core.restore.hook import store_for as _store_for  # noqa: PLC0415
            _store = await asyncio.to_thread(_store_for, _Ref.conversation(user_id, conversation_id))
            if _store is not None and _store.exists():
                await asyncio.to_thread(_store.repoint, move_result["repoint"])
        except Exception as _rb_exc:
            logger.warning("Promote Scenario 1: could not re-point the restore points conv=%s err=%s", conversation_id, _rb_exc)

        # TR-07: the record moves into the project's folder with the conversation
        try:
            from core.record.backend import get_backend as _record_backend  # noqa: PLC0415
            await asyncio.to_thread(_record_backend().move_conversation, user_id, conversation_id, body.project_id)
        except Exception as _rec_exc:
            logger.warning(
                "Promote Scenario 1: could not move the conversation record conv=%s project=%s err=%s",
                conversation_id, body.project_id, _rec_exc,
            )

        logger.info(
            "Conversation promoted to project: conv=%s project=%s files_moved=%d user=%s",
            conversation_id, body.project_id, move_result["files_moved"], user_id,
        )
        return {
            "conversation_id": conversation_id,
            "project_id": body.project_id,
            "scenario": "attach",
            "already_attached": False,
            "workspace_moved": True,
            "files_moved": move_result["files_moved"],
            "moved": move_result["moved_names"],
            "renamed": move_result["renamed"],
            "left": move_result["left"],
        }

    # ── Scenario 2: Copy specific files to project workspace ─────────────────
    src_dir = get_conversation_dir(user_id, conversation_id)
    dst_dir = get_project_dir(user_id, body.project_id)
    src_root = src_dir.resolve()

    promoted: List[str] = []
    errors: List[Dict[str, str]] = []

    # TR-09: files copied into the project are something the conversation did; take restore points so a rewind removes them
    from core.restore import direct as _restore_direct  # noqa: PLC0415
    _restore_token = await _restore_direct.begin_write(
        user_id, conversation_id, None,          # None: the target project is not this conversation's (its record must not move)
        [str(dst_dir / rel) for rel in body.files if isinstance(rel, str)], tool="promote_files")

    for rel_path in body.files:
        # Guard against path traversal
        try:
            target = (src_dir / rel_path).resolve()
        except Exception:
            errors.append({"file": rel_path, "error": "Invalid path"})
            continue
        if not str(target).startswith(str(src_root)):
            errors.append({"file": rel_path, "error": "Path traversal not allowed"})
            continue
        if not target.exists() or not target.is_file():
            errors.append({"file": rel_path, "error": "File not found in conversation workspace"})
            continue
        dst = dst_dir / rel_path
        try:
            await asyncio.to_thread(_copy_into_project, target, dst)      # Q-10: a big file must not stall the server
            promoted.append(rel_path)
        except Exception as exc:
            errors.append({"file": rel_path, "error": str(exc)})

    await _restore_direct.finish_write(_restore_token)
    logger.info(
        "Promoted %d file(s) from conv=%s to project=%s (errors=%d) user=%s",
        len(promoted), conversation_id, body.project_id, len(errors), user_id,
    )
    return {
        "conversation_id": conversation_id,
        "project_id": body.project_id,
        "scenario": "files",
        "promoted": promoted,
        "errors": errors,
    }


# ============================================================
# Conversation Attachments (B-066)
# ============================================================
# POST   /conversations/{id}/attachments   — link an attachment
# GET    /conversations/{id}/attachments   — list linked attachments
# DELETE /conversations/{id}/attachments/{ca_id}  — unlink
# ============================================================


class ConversationAttachmentLinkRequest(BaseModel):
    """
    Body for POST /conversations/{id}/attachments.

    Exactly one of the three fields must be set:
      attachment_id       — link a file/image from the attachment library
      conversation_ref_id — reference another conversation (summary injected)
      execution_ref_id    — reference a past execution (metrics injected)
    """
    attachment_id: Optional[str] = None
    conversation_ref_id: Optional[str] = None
    execution_ref_id: Optional[str] = None


class ConversationAttachmentResponse(BaseModel):
    conversation_attachment_id: str
    conversation_id: str
    attachment_type: str
    attachment_id: Optional[str] = None
    ref_conversation_id: Optional[str] = None
    ref_execution_id: Optional[str] = None
    message_id: Optional[str] = None
    rag_indexed: bool
    rag_job_id: Optional[str] = None
    created_at: Optional[str] = None


def _ca_to_response(ca) -> ConversationAttachmentResponse:
    return ConversationAttachmentResponse(
        conversation_attachment_id=ca.id,
        conversation_id=ca.conversation_id,
        attachment_type=ca.attachment_type,
        attachment_id=ca.attachment_id,
        ref_conversation_id=ca.ref_conversation_id,
        ref_execution_id=ca.ref_execution_id,
        message_id=ca.message_id,
        rag_indexed=ca.rag_indexed,
        rag_job_id=ca.rag_job_id,
        created_at=ca.created_at.isoformat() if ca.created_at else None,
    )


def _record_ref(convo):
    from core.record.backend import StreamRef  # noqa: PLC0415
    return StreamRef.conversation(convo.user_id, convo.id, getattr(convo, "project_id", None))


def _record_exists(ref) -> bool:
    from core.record.backend import get_backend  # noqa: PLC0415
    return get_backend().exists(ref)


def _reference_events(ref):
    """(events, model) of a conversation, in the shape the conversation-reference summary reads."""
    events: list = []
    model = "unknown"
    for rec in _record_view.live_records(ref, resolve=True):
        canon = rec.get("canon") or {}
        kind = rec.get("kind")
        if kind == "user" and rec.get("subtype") != "attachment_context":
            events.append({"type": "user_message", "content": canon.get("content") or ""})
        elif kind == "model_call" and _record_view.is_main_call(rec):
            if model == "unknown" and rec.get("model"):
                model = rec["model"]
            if canon.get("tool_calls"):
                events.append({"type": "tool_call", "calls": [
                    {"tool_name": c.get("name"), "args": c.get("arguments") or {}} for c in canon["tool_calls"]]})
            elif canon.get("content"):
                events.append({"type": "assistant_message", "content": canon["content"]})
        elif kind == "tool_result":
            events.append({"type": "tool_result", "results": [
                {"tool_name": canon.get("tool_name"), "result": json.dumps(canon.get("result"), ensure_ascii=False)}]})
    return events, model


async def _inject_context_message(db, conversation_id: str, content: str) -> str:
    """Insert an attachment context message and return its message_id.

    Uses role="user" (not "system") so that the history builder (core/record/history.py)
    includes it in the LLM message list.  role="system" messages are
    silently stripped by both _append_message_with_tools (no handler) and
    the worker.py post-build filter.  mtype="attachment_context" distinguishes
    these injected blocks from real user messages in any DB queries.
    """
    # TR-07: the record is the transcript; the id of the record is the id of the message.
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if convo is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    from core.record.recorder import RecordWriter  # noqa: PLC0415
    return await RecordWriter.for_conversation(
        convo.user_id, conversation_id, project_id=getattr(convo, "project_id", None)
    ).user_message(content, subtype="attachment_context")


@router.post("/conversations/{conversation_id}/attachments",
             response_model=ConversationAttachmentResponse)
async def link_attachment_to_conversation(
    conversation_id: str,
    body: ConversationAttachmentLinkRequest,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """
    Link an attachment (file/image/conversation-ref/execution-ref) to a conversation.

    **File / Image**
    The raw file is read from the blob store and a context summary is injected
    as a system message into the conversation history.  If the file's token
    estimate exceeds the inline threshold (32 000 tokens by default), the file
    is pushed to RAG instead and a notice message is injected.

    For **images**, the selected model must support vision (supports_vision=True).
    If it does not, a 422 is returned immediately.

    **conversation_ref**
    A summary of the referenced conversation (last 20 messages) is injected.

    **execution_ref**
    Key execution metrics and the outcome are injected as context.
    """
    from config.settings import get_user_session
    user_id = auth["user_id"]
    # get_user_session() always returns a dict (never falsy) -- its own
    # blank template already represents "unconfigured" honestly. The old
    # "or DEFAULT_SESSION" fallback here was unreachable dead code
    # (2026-07-27 cleanup).
    session = get_user_session(user_id)

    # Validate exactly one source
    sources = [body.attachment_id, body.conversation_ref_id, body.execution_ref_id]
    filled = [s for s in sources if s]
    if len(filled) != 1:
        raise HTTPException(
            status_code=400,
            detail="Exactly one of attachment_id, conversation_ref_id, or execution_ref_id must be provided.",
        )

    # Verify conversation ownership
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    # ── File / Image attachment ────────────────────────────────────────────────
    if body.attachment_id:
        att = await AttachmentRepo.get(db, body.attachment_id)
        if not att or att.user_id != user_id:
            raise HTTPException(status_code=404, detail="Attachment not found.")

        # Prevent duplicate linking
        existing_link = await ConversationAttachmentRepo.get_for_conversation_and_attachment(
            db, conversation_id, body.attachment_id
        )
        if existing_link:
            raise HTTPException(
                status_code=409,
                detail="This attachment is already linked to the conversation.",
            )

        # Image vision check
        if att.attachment_type == "image":
            prefs = await DBRepoModule.DBRepo.get_user_preferences(db, user_id=user_id)
            vision_ok = False
            if prefs:
                try:
                    from core.providers import capability_registry  # noqa: PLC0415
                    model_info = capability_registry.get_model(prefs.provider, prefs.model)
                    if model_info:
                        vision_ok = model_info.supports_vision
                except Exception:
                    pass
            if not vision_ok:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "The currently selected model does not support vision / image input. "
                        "Switch to a vision-capable model before attaching images."
                    ),
                )

        rag_indexed = False
        rag_job_id = None
        message_id = None

        if att.attachment_type == "image":
            # Images are always inline. This message is placeholder text; the real base64 is
            # read from Attachment.blob_path and forwarded at inference time via
            # ConversationAttachment.message_id (M-07: history.image_attachments_for_vision()
            # in core/memory/engine.py), but ONLY for a confirmed vision-capable model -- for any
            # other model this placeholder is genuinely all the agent sees, by design.
            context_text = (
                f"[IMAGE ATTACHMENT]\n"
                f"Filename: {att.filename or 'image'}\n"
                f"Type: {att.mime_type or 'image'}\n"
                f"Size: {att.size_bytes or 0:,} bytes\n\n"
                f"An image has been attached to this conversation. "
                f"Refer to it when answering the user's next message."
            )
            async with AsyncSessionLocal() as write_db:
                message_id = await _inject_context_message(write_db, conversation_id, context_text)

        else:
            # Text/document file
            token_est = att.token_estimate or 0
            if token_est >= INLINE_TOKEN_THRESHOLD:
                # RAG path — ingest the file asynchronously
                from api.rag import _run_ingestion_job  # noqa: PLC0415
                if att.blob_path:
                    raw_bytes = await asyncio.to_thread(
                        read_file_blob, user_id, att.blob_path, att.project_id
                    )
                    if raw_bytes:
                        rag_job_id = str(__import__("uuid").uuid4())
                        asyncio.create_task(
                            _run_ingestion_job(
                                rag_job_id,
                                user_id,
                                att.filename or att.blob_path,
                                raw_bytes,
                                att.blob_path,
                                convo.project_id,
                            )
                        )
                        rag_indexed = True

                context_text = (
                    f"[FILE ATTACHMENT — RAG INDEXED]\n"
                    f"Filename: {att.filename or 'file'}\n"
                    f"Type: {att.mime_type or 'document'}\n"
                    f"Size: {att.size_bytes or 0:,} bytes  |  ~{token_est:,} tokens\n\n"
                    f"This file has been indexed in your knowledge base. "
                    f"Use rag_retrieve to search its content when answering questions about it."
                )
            else:
                # Inline path — read file content and inject as context
                raw_bytes = await asyncio.to_thread(
                    read_file_blob, user_id, att.blob_path or "", att.project_id
                ) if att.blob_path else None

                if raw_bytes:
                    from core.files.parser import parse_file  # noqa: PLC0415
                    try:
                        parsed = await asyncio.to_thread(parse_file, att.filename or "file", raw_bytes)
                        file_text = parsed.get("text") or ""
                    except Exception:
                        file_text = "[Could not extract text from file]"
                else:
                    file_text = "[File content unavailable]"

                context_text = (
                    f"[FILE ATTACHMENT — INLINE]\n"
                    f"Filename: {att.filename or 'file'}\n"
                    f"Type: {att.mime_type or 'document'}\n"
                    f"Size: {att.size_bytes or 0:,} bytes  |  ~{token_est:,} tokens\n\n"
                    f"--- FILE CONTENT START ---\n"
                    f"{file_text}\n"
                    f"--- FILE CONTENT END ---"
                )

            async with AsyncSessionLocal() as write_db:
                message_id = await _inject_context_message(write_db, conversation_id, context_text)

        # Record the link
        async with AsyncSessionLocal() as write_db:
            ca = await ConversationAttachmentRepo.create(
                write_db,
                conversation_id=conversation_id,
                user_id=user_id,
                attachment_type=att.attachment_type,
                attachment_id=att.id,
                message_id=message_id,
                rag_indexed=rag_indexed,
                rag_job_id=rag_job_id,
            )

        logger.info(
            "Attachment linked to conversation",
            extra={
                "user_id": user_id,
                "conversation_id": conversation_id,
                "attachment_id": att.id,
                "rag_indexed": rag_indexed,
            },
        )
        return _ca_to_response(ca)

    # ── Conversation reference ────────────────────────────────────────────────
    if body.conversation_ref_id:
        import json as _json
        from utils.workspace import get_conversation_dir
        from prompts.memory import CONVERSATION_EXPORT_PROMPT
        from core.providers.fallback_call import resolve_and_call_once
        from core.tools.user_registry import UserToolRegistry

        ref_convo = await DBRepoModule.DBRepo.get_conversation(db, body.conversation_ref_id)
        if not ref_convo or ref_convo.user_id != user_id:
            raise HTTPException(status_code=404, detail="Referenced conversation not found.")

        title = ref_convo.title or "Untitled"
        from core.record.backend import get_backend as _backend_for_ref  # noqa: PLC0415
        ref_ref = _record_ref(ref_convo)
        date_str = ref_convo.created_at.strftime("%Y-%m-%d") if ref_convo.created_at else "unknown"

        if _record_exists(ref_ref):
            # The summary is built from the referenced conversation's RECORD and cached beside it, keyed by the
            # newest sequence number (a new message makes a new summary; the same record is never summarised twice).
            last_seq = _record_view.last_seq(ref_ref)
            stamp = f"<!-- seq:{last_seq} -->\n"
            cached = _backend_for_ref().read_aux(ref_ref, "reference-summary.md")
            if cached and cached.startswith(stamp):
                summary_content = cached[len(stamp):]
            else:
                events, model_used = _reference_events(ref_ref)
                genuine_events = events
                if len(genuine_events) <= 15:
                    # ── Pure-code summary (fast, free) ────────────────────────
                    md_lines = [
                        f"# {title}",
                        f"**Date:** {date_str}  **Events:** {len(genuine_events)}  **Model:** {model_used}",
                        "",
                        "## Transcript",
                        "",
                    ]
                    for e in events:
                        etype = e.get("type")
                        if etype == "user_message":
                            md_lines.append(f"**User:** {(e.get('content') or '').strip()}")
                            md_lines.append("")
                        elif etype == "assistant_message":
                            content_val = (e.get("content") or "").strip()
                            if content_val:
                                md_lines.append(f"**Assistant:** {content_val}")
                                md_lines.append("")
                        elif etype == "tool_call":
                            for call in e.get("calls", []):
                                args_str = json.dumps(call.get("args", {}), ensure_ascii=False)[:300]
                                md_lines.append(f"**Tool call:** `{call.get('tool_name')}({args_str})`")
                        elif etype == "tool_result":
                            for res in e.get("results", []):
                                result_str = str(res.get("result", ""))[:400]
                                md_lines.append(f"**Tool result** `{res.get('tool_name')}`: {result_str}")
                                md_lines.append("")
                    summary_content = "\n".join(md_lines)
                else:
                    # ── LLM summary (> 15 genuine events) ────────────────────
                    import json as _json
                    from prompts.memory import CONVERSATION_EXPORT_PROMPT
                    from core.providers.fallback_call import resolve_and_call_once
                    from core.tools.user_registry import UserToolRegistry
                    transcript_lines: list[str] = []
                    for e in events:
                        etype = e.get("type")
                        if etype == "user_message":
                            transcript_lines.append(f'USER: {e.get("content", "")}')
                        elif etype == "assistant_message":
                            if e.get("content"):
                                transcript_lines.append(f'ASSISTANT: {e.get("content", "")}')
                        elif etype == "tool_call":
                            for call in e.get("calls", []):
                                transcript_lines.append(
                                    f'TOOL_CALL: {call.get("tool_name")}({_json.dumps(call.get("args", {}))[:300]})'
                                )
                        elif etype == "tool_result":
                            for res in e.get("results", []):
                                transcript_lines.append(
                                    f'TOOL_RESULT ({res.get("tool_name")}): {str(res.get("result", ""))[:500]}'
                                )
                    export_prompt = CONVERSATION_EXPORT_PROMPT.format(
                        title=title, date=date_str, message_count=len(genuine_events), model=model_used,
                    )
                    # Resolve-Attempt-Record tier (V6.8): the user is waiting on this synchronous request and sees any
                    # failure at once, so a manual retry is the natural recovery path.
                    try:
                        summary_content = await resolve_and_call_once(
                            session=session,
                            system_prompt=export_prompt,
                            messages=[{"role": "user", "content": "\n".join(transcript_lines)}],
                            user_id=user_id,
                            tools=UserToolRegistry(default_tools=False, enabled_tools=[]),
                            caller_tag="conversation_ref.summarize",
                        )
                    except Exception as exc:
                        logger.warning(
                            "Conversation-ref summary generation failed",
                            exc_info=exc,
                            extra={"user_id": user_id, "conversation_ref_id": body.conversation_ref_id},
                        )
                        raise HTTPException(
                            status_code=502,
                            detail=f"Failed to summarize referenced conversation: {exc}",
                        ) from exc
                _backend_for_ref().write_aux(ref_ref, "reference-summary.md", stamp + summary_content)
        else:
            summary_content = f"# {title}\n\n(This conversation has no messages.)"

        context_text = (
            f"[CONVERSATION REFERENCE]\n"
            f"ID: {body.conversation_ref_id}\n"
            f"Title: {title}\n\n"
            f"{summary_content}"
        )

        async with AsyncSessionLocal() as write_db:
            message_id = await _inject_context_message(write_db, conversation_id, context_text)

        async with AsyncSessionLocal() as write_db:
            ca = await ConversationAttachmentRepo.create(
                write_db,
                conversation_id=conversation_id,
                user_id=user_id,
                attachment_type="conversation_ref",
                ref_conversation_id=body.conversation_ref_id,
                message_id=message_id,
            )
        return _ca_to_response(ca)

    # ── Execution reference ───────────────────────────────────────────────────
    if body.execution_ref_id:
        async with AsyncSessionLocal() as read_db:
            exec_row = await ExecutionMetricsRepo.get(read_db, body.execution_ref_id)
        if not exec_row or exec_row.user_id != user_id:
            raise HTTPException(status_code=404, detail="Execution not found.")

        duration_s = (exec_row.duration_ms or 0) / 1000
        lines: List[str] = [
            f"[EXECUTION REFERENCE]",
            f"Execution ID: {exec_row.execution_id}",
            f"Status: {exec_row.status}",
            f"Model: {exec_row.model_used or 'unknown'}  Provider: {exec_row.provider_used or 'unknown'}",
            f"Duration: {duration_s:.1f}s   Steps: {exec_row.total_steps}",
            f"Tokens: {exec_row.prompt_tokens} prompt + {exec_row.completion_tokens} completion",
            f"Termination: {exec_row.termination_reason or 'n/a'}",
        ]

        # ── Agent memory entries produced during this execution ────────────────
        # AgentMemoryEntry rows tagged with source_execution_id capture what the
        # agent learned: errors hit, decisions made, state at completion, artifacts
        # produced. This is the actual substance of the execution — far more useful
        # than metrics alone. Sensitive entries are excluded (placeholder only).
        agent_entries_stmt = (
            select(AgentMemoryEntry)
            .where(AgentMemoryEntry.source_execution_id == body.execution_ref_id)
            .order_by(AgentMemoryEntry.created_at.asc())
        )
        agent_entries_result = await db.execute(agent_entries_stmt)
        agent_entries = list(agent_entries_result.scalars().all())

        if agent_entries:
            type_labels = {
                "error":    "⚠️ Errors Encountered",
                "success":  "✅ Approaches That Worked",
                "decision": "📌 Decisions Made",
                "state":    "📍 State at Completion",
                "artifact": "📎 Artifacts Produced",
                "note":     "📝 Notes",
            }
            grouped: Dict[str, List[str]] = {}
            for e in agent_entries:
                if e.sensitive:
                    grouped.setdefault(e.entry_type, []).append("[sensitive — content hidden]")
                else:
                    grouped.setdefault(e.entry_type, []).append(e.content.strip())

            lines.append("\n--- AGENT MEMORY ENTRIES ---")
            for etype, items in grouped.items():
                label = type_labels.get(etype, etype.title())
                lines.append(f"\n{label}")
                for item in items:
                    lines.append(f"- {item}")
            lines.append("--- END AGENT MEMORY ---")

        lines.append("\nThis execution is provided as context for the current conversation.")
        context_text = "\n".join(lines)

        async with AsyncSessionLocal() as write_db:
            message_id = await _inject_context_message(write_db, conversation_id, context_text)

        async with AsyncSessionLocal() as write_db:
            ca = await ConversationAttachmentRepo.create(
                write_db,
                conversation_id=conversation_id,
                user_id=user_id,
                attachment_type="execution_ref",
                ref_execution_id=body.execution_ref_id,
                message_id=message_id,
            )
        return _ca_to_response(ca)

    # Should never reach here due to validation above
    raise HTTPException(status_code=400, detail="No attachment source specified.")


@router.get("/conversations/{conversation_id}/attachments",
            response_model=List[ConversationAttachmentResponse])
async def list_conversation_attachments(
    conversation_id: str,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """
    List all attachments linked to a conversation, in the order they were added.
    """
    user_id = auth["user_id"]
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    items = await ConversationAttachmentRepo.list_for_conversation(db, conversation_id)
    return [_ca_to_response(ca) for ca in items]


@router.delete("/conversations/{conversation_id}/attachments/{ca_id}", response_model=UnlinkAttachmentResponse)
async def unlink_conversation_attachment(
    conversation_id: str,
    ca_id: str,
    auth=Depends(get_current_auth),
    db=Depends(get_db),
):
    """
    Unlink an attachment from a conversation.

    This removes the ConversationAttachment record only.  The injected context
    message remains in the conversation history (it's already part of the thread).
    The file in the attachment library is NOT deleted — use DELETE /attachments/{id}
    for that separately.
    """
    user_id = auth["user_id"]
    convo = await DBRepoModule.DBRepo.get_conversation(db, conversation_id)
    if not convo or convo.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    ca = await ConversationAttachmentRepo.get(db, ca_id)
    if not ca or ca.conversation_id != conversation_id or ca.user_id != user_id:
        raise HTTPException(status_code=404, detail="Conversation attachment not found.")

    async with AsyncSessionLocal() as write_db:
        await ConversationAttachmentRepo.delete(write_db, ca_id)

    logger.info(
        "Conversation attachment unlinked",
        extra={"user_id": user_id, "conversation_id": conversation_id, "ca_id": ca_id},
    )
    return {"status": "ok", "unlinked_ca_id": ca_id}
