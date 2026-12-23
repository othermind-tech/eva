# api/events.py
"""
B-051: User-Facing Event SSE Feed — LocalBroker edition.

GET /events/stream
    Opens a Server-Sent Events stream for the authenticated user.

    Receives events from LocalBroker via a per-connection asyncio.Queue —
    delivery is instantaneous (no poll delay).

Authentication (same as /executions/{id}/stream):
    1. ?sse_token=<uuid>           browser EventSource (can't set headers)
    2. Authorization: Bearer <jwt> standard clients

Event data format (JSON string in each SSE "data:" line, tagged with a
matching "event: <name>" line so EventSource.addEventListener(name, ...)
fires correctly):
    {
        "event":        str,    # "execution.completed" | "execution.failed" |
                                # "execution.cancelled" | "execution.aborted" |
                                # "execution.awaiting_wakeup" | "wakeup.resolved" |
                                # (P-19 Phase 3) "daemon.completed" |
                                # "daemon.failed" | "daemon.cancelled" (a rejected or
                                # timed-out approval, or a user cancel) |
                                # "daemon.triggered" (a run started) | "daemon.updated" (the line of waiting runs changed,
                                # or a run was recorded and none is next); both with conversation_id (the daemon's id),
                                # running and queued_runs | "conversation.titled" |
                                # "execution.awaiting_approval" | "execution.approval_resolved"
                                # (a tool call waits for the user's decision, and how it ended; any run, daemon
                                # runs included, with extra fields: execution_mode, conversation_id, tool_name,
                                # scope, approval_token, and expires_at / decision) |
                                # "execution.awaiting_plan_approval" | "execution.plan_approval_resolved"
                                # (execution_mode, conversation_id, plan_approval_token, and expires_at / decision:
                                # approved, edited, rejected, timed_out, cancelled) |
                                # "execution.awaiting_input" | "execution.input_resolved" (UX-03: the model asked the user a
                                # question with ask_user; execution_mode, conversation_id, question_token, and questions,
                                # expires_at / outcome: answered, dismissed, timed_out, cancelled) |
                                # "task.suggested" | "task.suggestion_resolved" (suggest a task: the model offered the user a
                                # task as a card with suggest_task; extra fields: execution_mode, conversation_id, suggestion
                                # (the card without its prompt: id, title, description, status, ...) and, on the second,
                                # outcome: started, dismissed, withdrawn (by the model, or by a rewind), reopened (a rewind undone);
                                # the user's own start or dismiss reaches every open window too, so each one takes the card off) |
                                # "execution.awaiting_removal" | "execution.removal_resolved" (P-29: the model asks to remove
                                # child chats whose work is done; execution_mode, conversation_id, removal_token, and plan,
                                # expires_at / outcome: removed, declined, timed_out, cancelled) |
                                # "conversations.removed" (P-29: chats removed by their parent, or with it; conversation_ids:
                                # drop them from the list) |
                                # "chat.message" (P-30: a message between a parent and a child; message_id, state: sent |
                                # delivered | held, how: next_step | woke | next_turn, direction, kind: message | report,
                                # from_/to_ conversation_id, execution_id and name) |
                                # "execution.awaiting_step_extension" | "execution.step_extension_resolved"
                                # (execution_mode, conversation_id, step_extension_token, and steps_used, max_steps,
                                # extensions_used, extensions_max, expires_at / decision: continued, stopped,
                                # timed_out, cancelled) |
                                # (background-process-supervision Phase 3)
                                # "process.stopped" | "process.crashed"
        "execution_id": str,
        "user_id":      str,
        "daemon_name":  str | null,
        "summary":      str,
        "ts":           float
    }

    A background delegation (delegate_to_agent with background=true) is an execution of its own and ends with
    execution.completed | execution.failed | execution.cancelled; `execution_id` is its own id (the one its `started`
    frame and its row in GET /conversations/{id}/delegations carry), `daemon_name` its agent's name, and the payload adds
    `conversation_id`, `parent_call_id`, `lane_id`, `background: true` and `status` so the row can be found.

Heartbeat:
    A comment line (": heartbeat") is sent every 30 s when no events arrive,
    keeping the connection alive through proxies and load balancers.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from api.eva_response import _resolve_sse_auth
from config.settings import SSE_HEARTBEAT_SECONDS
from core.broker import local_broker as _broker

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/events", tags=["Events"])

_HEARTBEAT_SECONDS = SSE_HEARTBEAT_SECONDS


@router.get(
    "/stream",
    summary="Stream user-facing events as SSE (B-051)",
    response_class=StreamingResponse,
)
async def event_stream(
    request: Request,
    sse_token: Optional[str] = Query(default=None),
):
    """
    Open a long-lived Server-Sent Events connection.

    Stays open until the client disconnects.  Each event published by the
    worker (execution completed/failed, daemon completed/failed, conversation
    titled) is forwarded as an ``event: <name>`` / ``data: <json>`` SSE pair —
    the name is the payload's own "event" field, so a client using
    ``EventSource.addEventListener(name, ...)`` receives it as that named
    type rather than the generic "message" type.

    A ``: connected`` comment line is sent as soon as the feed is subscribed, so the client (and any proxy in front) sees the response
    at once. Heartbeat comment lines are sent every 30 s to prevent proxy timeouts.
    """
    user_id = await _resolve_sse_auth(request, sse_token)

    async def _generator():
        sub = _broker.subscribe_events(user_id)
        last_heartbeat = time.monotonic()

        try:
            # Say something at once, after subscribing (so nothing that follows is missed). A response's headers reach the
            # client with its first body byte when a proxy (the Vite dev proxy, for one) sits in between, so a quiet feed would
            # make the page wait for the first heartbeat, up to 30 s, before it knew the feed was open (2026-12-15). A comment
            # line is ignored by EventSource and by the frontend's own reader.
            yield ": connected\n\n"
            while True:
                # Check for client disconnect first.
                if await request.is_disconnected():
                    break

                remaining_hb = _HEARTBEAT_SECONDS - (time.monotonic() - last_heartbeat)
                wait_seconds = max(0.1, min(remaining_hb, 5.0))

                try:
                    payload = await asyncio.wait_for(
                        sub.queue.get(), timeout=wait_seconds
                    )
                    event_name = payload.get("event", "message")
                    yield f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"
                    last_heartbeat = time.monotonic()
                except asyncio.TimeoutError:
                    now = time.monotonic()
                    if now - last_heartbeat >= _HEARTBEAT_SECONDS:
                        yield ": heartbeat\n\n"
                        last_heartbeat = now

        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("SSE events generator error: %s", exc)
        finally:
            _broker.unsubscribe_events(user_id, sub)
            logger.debug("SSE events: unsubscribed user=%s", user_id)

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
