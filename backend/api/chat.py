from fastapi import APIRouter, Depends, HTTPException

from api.deps import get_db
from api.schemas.requests import ChatRequest
from api.schemas.responses import ChatAcceptedResponse
from core.auth.dependencies import get_chat_auth
from core.chat.errors import ChatRejected
from core.chat.submit import submit_chat

router = APIRouter()


@router.post("/chat", response_model=ChatAcceptedResponse)
async def chat_endpoint(
    request: ChatRequest,
    auth=Depends(get_chat_auth),
    db=Depends(get_db),
):
    """
    Submit-only chat endpoint: validate, record the user's message, create the execution, enqueue the job, answer 202.

    No execution logic here, and no business logic either: the steps and their order are in core/chat/submit.py (Q-02).
    A refusal (424, 400, 403, 404, 409, 500) comes back from there as ChatRejected with its status and detail.
    """
    try:
        return await submit_chat(
            db,
            user_id=auth["user_id"],
            session_id=auth["session_id"],
            message=request.message,
            conversation_id=request.conversation_id,
            project_id=request.project_id,
        )
    except ChatRejected as rejected:
        raise HTTPException(status_code=rejected.status_code, detail=rejected.detail)
