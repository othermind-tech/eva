# core/tools/approval.py
"""
Human-in-the-Loop Approval Gate for EVA.

Architecture
------------
When the dispatcher decides that a tool call requires human approval it calls
``gate_approval()``.  That function:

  1. Generates a unique ``approval_token`` (UUID).
  2. Registers a broker key ``approval_pending:{token}`` so that the
     approve/reject API endpoints can validate the token.
  3. Transitions the execution status to AWAITING_APPROVAL (memory + broker).
  4. Appends an ``approval_required`` chunk directly to the execution's shadow
     buffer so the SSE consumer forwards it to the client.
  5. Blocks via ``client.blpop("approval_decision:{token}", timeout)`` until
     the API server (or timeout) pushes a decision — while a background
     heartbeat task extends the execution key TTL so it cannot expire during
     the wait.
  6. Reads the decision and transitions back to RUNNING (approve) or
     CANCELLED (reject / timeout).
  7. Returns ``True`` (proceed) or ``False`` (abort).

Cross-process signalling
------------------------
In LocalBroker mode the worker runs in-process with the FastAPI server, but
the blpop/rpush mailbox pattern is preserved via the LocalRedisAdapter so the
approval flow works identically:

  gate_approval()     →  blpop("approval_decision:{token}", timeout=N)
  resolve_approval()  →  rpush("approval_decision:{token}", "1"|"0")

Per-Conversation Auto-Approval (ToolApprovalMode.PER_CONVERSATION)
-------------------------------------------------------------------
Conversation approval state is stored in the broker under the key
``conv_approved:{conversation_id}`` with a 7-day TTL.  This survives worker
restarts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Dict, Optional
from uuid import uuid4

from config.settings import (
    TOOL_APPROVAL_TIMEOUT_SECONDS,
    APPROVAL_HEARTBEAT_INTERVAL_SECONDS,
    APPROVAL_CANCEL_POLL_SECONDS,
    PER_CONV_APPROVAL_TTL_SECONDS,
    APPROVAL_ARGS_PREVIEW_MAX_LEN,
)
from core.event_bus import event_bus
from core.events import ToolApprovalRequested, ToolApprovalResolved
from core.execution.gate_markers import GATE_KIND_APPROVAL, delete_gate_marker, write_gate_marker
from core.execution.models import ExecutionStatus
from core.execution.state_machine import ExecutionStateMachine
from core.execution.redis_registry import redis_execution_registry
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Per-conversation approval tracking — broker-backed
# ---------------------------------------------------------------------------
# Scopes where "no" (or no answer in time) means "not this call", and the run goes on. Every other rejection cancels the run.
_CONTINUE_IF_REJECTED = ("delegation",)
# Scopes whose approval is not remembered for the conversation: it is for that path (recorded by the caller), that call or that agent.
_NOT_REMEMBERED = ("path", "risk", "delegation")

# TTL for the conv_approved key — see config.settings.PER_CONV_APPROVAL_TTL_SECONDS
_CONV_APPROVED_TTL = PER_CONV_APPROVAL_TTL_SECONDS


def _conv_approved_key(conversation_id: str, scope: str) -> str:
    # Two separate approvals per conversation: "tool" (tool_approval_mode, the original key, unchanged) and
    # "policy" (policy_approval_mode). Approving a tool call must not approve policy changes, nor the reverse.
    return f"conv_approved:{conversation_id}" if scope == "tool" else f"conv_approved:{scope}:{conversation_id}"


def _path_approved_key(conversation_id: str, path: str) -> str:
    import hashlib
    return f"conv_approved:path:{conversation_id}:{hashlib.sha256(path.encode('utf-8', 'replace')).hexdigest()[:20]}"


async def is_path_approved(conversation_id: str, path: str) -> bool:
    """True if the user already approved this exact protected path in this conversation (S-13)."""
    client = await redis_execution_registry.connect()
    return bool(await client.exists(_path_approved_key(conversation_id, path)))


async def mark_path_approved(conversation_id: str, path: str) -> None:
    """Remember an approval of one protected path for this conversation (not of protected paths in general)."""
    client = await redis_execution_registry.connect()
    await client.setex(_path_approved_key(conversation_id, path), _CONV_APPROVED_TTL, "1")


async def is_conversation_approved(conversation_id: str, scope: str = "tool") -> bool:
    """
    Return True if the user already approved a tool call (scope "tool") or a policy change (scope "policy")
    in this conversation.

    State is stored in the broker so it survives worker restarts.
    """
    client = await redis_execution_registry.connect()
    return bool(await client.exists(_conv_approved_key(conversation_id, scope)))


async def mark_conversation_approved(conversation_id: str, scope: str = "tool") -> None:
    """
    Record that the user approved a tool call (or, scope "policy", a policy change) in this conversation.

    Stored in the broker with a 7-day TTL so it survives worker restarts.
    """
    client = await redis_execution_registry.connect()
    await client.setex(_conv_approved_key(conversation_id, scope), _CONV_APPROVED_TTL, "1")
    logger.debug(
        "Conversation marked as approved for tool auto-execution",
        extra={"conversation_id": conversation_id, "scope": scope},
    )


# ---------------------------------------------------------------------------
# Broker key helpers
# ---------------------------------------------------------------------------

def _pending_key(token: str) -> str:
    """Key that signals the token is still awaiting a decision."""
    return f"approval_pending:{token}"


def _decision_key(token: str) -> str:
    """List key: gate_approval() blpops this; resolve_approval() rpushes to it."""
    return f"approval_decision:{token}"


# ---------------------------------------------------------------------------
# Resolve (called by approve / reject API endpoints — API server process)
# ---------------------------------------------------------------------------

async def resolve_approval(token: str, approved: bool) -> bool:
    """
    Signal the waiting ``gate_approval()`` coroutine (in the worker process)
    via the broker.

    Parameters
    ----------
    token    : The ``approval_token`` from the SSE event.
    approved : True to allow the tool to run; False to cancel.

    Returns
    -------
    True if the token was found and resolved, False if unknown (already
    timed-out or never issued).
    """
    client = await redis_execution_registry.connect()

    # Validate token is still pending (not timed out / already resolved).
    exists = await client.exists(_pending_key(token))
    if not exists:
        logger.warning(
            "resolve_approval: unknown or expired token",
            extra={"token": token},
        )
        return False

    # Push decision to the mailbox list that gate_approval() is blpop-ing.
    decision = "1" if approved else "0"
    await client.rpush(_decision_key(token), decision)
    # Give the decision key a short TTL so it self-cleans if blpop already
    # timed out before we pushed.
    await client.expire(_decision_key(token), 120)

    # Remove the pending marker so duplicate resolve calls are rejected.
    await client.delete(_pending_key(token))

    logger.info(
        "Approval resolved",
        extra={"token": token, "approved": approved},
    )
    return True


# ---------------------------------------------------------------------------
# Args preview sanitiser
# ---------------------------------------------------------------------------

# Keys whose values should be redacted (case-insensitive substring match).
_SENSITIVE_PATTERNS = re.compile(
    r"password|token|secret|api[_\-]?key|auth|credential|bearer",
    re.IGNORECASE,
)
_MAX_VALUE_LEN = APPROVAL_ARGS_PREVIEW_MAX_LEN


def _sanitise_value(key: str, value: Any, max_len: Optional[int] = None) -> Any:
    """Redact sensitive values; truncate long strings (at `max_len`, default the setting)."""
    if _SENSITIVE_PATTERNS.search(key):
        return "<redacted>"
    limit = max_len if isinstance(max_len, int) and max_len > 0 else _MAX_VALUE_LEN
    if isinstance(value, str) and len(value) > limit:
        # the total is stated: the user must be able to see that there is more than the card shows
        return value[:limit] + f"…<truncated, {len(value)} characters in all>"
    return value


def build_args_preview(arguments: Dict[str, Any], max_len: Optional[int] = None) -> str:
    """
    Return a compact, human-readable JSON summary of ``arguments`` suitable
    for display in the approval UI.  Sensitive keys are redacted and long
    strings are truncated, at APPROVAL_ARGS_PREVIEW_MAX_LEN characters unless the tool asks for more (``max_len``): a tool whose
    argument IS the thing being approved (the text of a script that will run unattended) must show all of it.
    """
    sanitised = {k: _sanitise_value(k, v, max_len) for k, v in arguments.items()}
    try:
        return json.dumps(sanitised, ensure_ascii=False)
    except Exception:
        return str(sanitised)


# ---------------------------------------------------------------------------
# State-transition helpers
# ---------------------------------------------------------------------------

def _transition_execution(execution, new_status: ExecutionStatus) -> None:
    """Update the in-memory execution status via the state machine."""
    ExecutionStateMachine.assert_transition_allowed(
        execution.execution_id,
        execution.status,
        new_status,
    )
    execution.status = new_status
    logger.debug(
        "Approval gate: execution status transition",
        extra={
            "execution_id": execution.execution_id,
            "new_status": new_status.value,
        },
    )


async def _cancelled_meanwhile(execution, client) -> bool:
    """Was the run cancelled (or aborted) while it waited for an answer? The token is set by POST /cancel and by a daemon's cancel
    watcher; the broker's status is the other signal (a cancel marks it before anything else sees it)."""
    if getattr(getattr(execution, "cancel_token", None), "cancelled", False) is True:
        return True
    try:
        status = await client.hget(f"execution:{execution.execution_id}", "status")
    except Exception:  # noqa: BLE001 -- not being able to look is not a cancel
        return False
    if isinstance(status, bytes):
        status = status.decode("utf-8", "replace")
    return status in (ExecutionStatus.CANCELLED.value, ExecutionStatus.ABORTED.value)


async def _publish_gate_event(execution, event: str, *, summary: str, **fields: Any) -> None:
    """
    Publish `execution.awaiting_approval` / `execution.approval_resolved` on the user's event feed (/events/stream).

    `daemon_name` is the daemon's name for a daemon run, the helper's name for a background delegation (as its finish event sends
    it) and None for any other run; `execution_mode` and
    `conversation_id` let the client tell a chat from a daemon and open the right view. Never raises: a failed
    notification must not change the outcome of the approval.
    """
    try:
        from core.events_publisher import publish_user_event
        named = getattr(execution, "execution_mode", None) in ("daemon", "subagent_background")
        await publish_user_event(
            user_id=execution.user_id,
            event=event,
            execution_id=execution.execution_id,
            summary=summary,
            daemon_name=getattr(execution, "caller_agent_name", None) if named else None,
            extra={
                "execution_mode": getattr(execution, "execution_mode", None),
                "conversation_id": execution.conversation_id,
                **fields,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Approval gate: could not publish %s (non-fatal): %s", event, exc)


MAX_PURPOSE_CHARS = 200


def purpose_for(execution, tool_name: str, arguments: Any) -> Optional[str]:
    """
    What the call is for, in one short line, for the approval prompt (2026-12-07): the model's own
    reason when the tool has one (``purpose_arg``, e.g. shell's ``description``), else the title of the plan step the run is on, else
    None. One line, control characters removed, at most MAX_PURPOSE_CHARS. It is the model's claim, never checked against the call:
    the prompt shows it beside the call itself, which stays what the user approves. Never raises.
    """
    try:
        text = None
        try:
            from core.tools.registry import DefaultToolRegistry  # noqa: PLC0415
            arg = getattr(DefaultToolRegistry.all().get(tool_name), "purpose_arg", None)
        except Exception:  # noqa: BLE001
            arg = None
        if arg and isinstance(arguments, dict) and isinstance(arguments.get(arg), str):
            text = arguments.get(arg)
        if not (text or "").strip():
            text = getattr(execution, "current_step_title", None)
        if not isinstance(text, str):
            return None
        text = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
        if len(text) > MAX_PURPOSE_CHARS:
            text = text[: MAX_PURPOSE_CHARS - 1].rstrip() + "…"
        return text or None
    except Exception:  # noqa: BLE001
        return None


async def _push_approval_event_to_stream(
    execution_id: str,
    tool_name: str,
    authority: str,
    args_preview: str,
    approval_token: str,
    scope: str = "tool",
    note: Optional[str] = None,
    expires_at: Optional[float] = None,
    purpose: Optional[str] = None,
) -> None:
    """
    Write an ``approval_required`` chunk directly into the execution's shadow
    buffer so the SSE consumer forwards it to the client.

    The chunk includes ``execution_id`` so that the client can immediately
    call POST /executions/{execution_id}/approve|reject without a separate
    lookup step.
    """
    from core.broker import local_broker as _broker
    buf = _broker.get_shadow_buffer(execution_id)
    await buf.append({
        "type": "approval_required",
        "execution_id": execution_id,   # client needs this for approve/reject URLs
        "tool_name": tool_name,
        "authority": authority,
        "args_preview": args_preview,
        "approval_token": approval_token,
        # "tool" | "policy" | "path": a policy request asks to change the project's rules (policies.eva); a path
        # request asks to touch a protected file or folder (S-13)
        "scope": scope,
        # (a "delegation" request asks to start a subagent after the user stopped one; rejecting it does not stop the run)
        # why the user is being asked, when that is not obvious from the tool (e.g. which protected pattern matched)
        "note": note,
        # When the wait ends by itself (epoch seconds): the prompt of a run nobody is watching (a daemon) shows it
        "expires_at": expires_at,
        # What the call is for, in the model's own words (shell's `description`), else the plan step's title, else null (2026-12-07)
        "purpose": purpose,
    })
    logger.debug(
        "Approval gate: approval_required event pushed to SSE stream",
        extra={"execution_id": execution_id, "approval_token": approval_token},
    )


# ---------------------------------------------------------------------------
# Heartbeat task (keeps execution key alive during long approval waits)
# ---------------------------------------------------------------------------

# How often (in seconds) the heartbeat refreshes broker key TTLs while waiting.
_APPROVAL_HEARTBEAT_INTERVAL = APPROVAL_HEARTBEAT_INTERVAL_SECONDS


async def _approval_heartbeat(
    execution_id: str,
    pending_key: str,
    extended_ttl: int,
) -> None:
    """
    Background task that extends the execution and pending-token key TTLs
    every ``_APPROVAL_HEARTBEAT_INTERVAL`` seconds.

    Prevents the execution hash from expiring while the gate is blocking on
    blpop (which can wait up to TOOL_APPROVAL_TIMEOUT_SECONDS).
    Cancelled by gate_approval() via the finally block that wraps the blpop.
    """
    client = await redis_execution_registry.connect()
    while True:
        await asyncio.sleep(_APPROVAL_HEARTBEAT_INTERVAL)
        try:
            await client.expire(f"execution:{execution_id}", extended_ttl)
            await client.expire(pending_key, extended_ttl)
            logger.debug(
                "Approval gate heartbeat: extended key TTLs",
                extra={"execution_id": execution_id},
            )
        except Exception as exc:
            logger.warning(
                "Approval gate heartbeat: failed to extend key TTLs",
                extra={"execution_id": execution_id, "error": str(exc)},
            )


# ---------------------------------------------------------------------------
# Main gate function (called by dispatcher — worker process)
# ---------------------------------------------------------------------------

async def _record_gate(execution, canon: Dict[str, Any]) -> None:
    """TR-07 (shadow mode): a gate opening or closing goes on the conversation record. Never raises."""
    from core.record.context import record_event  # noqa: PLC0415
    await record_event(execution, "gate", {"gate": "tool_approval", **canon})


async def gate_approval(
    *,
    execution,
    call_id: str,
    tool_name: str,
    authority: str,
    arguments: Dict[str, Any],
    timeout_seconds: int = TOOL_APPROVAL_TIMEOUT_SECONDS,
    scope: str = "tool",
    note: Optional[str] = None,
    preview_max_len: Optional[int] = None,
    outcome: Optional[Dict[str, str]] = None,
) -> bool:
    """
    Pause execution until the user approves or rejects the pending tool call.

    Uses broker blpop/rpush for cross-process signalling (works whether the
    worker runs in-process or as a separate process via LocalRedisAdapter).
    A background heartbeat task extends the execution key TTL every 60 s
    so that long waits (e.g. user away for 30 minutes) do not cause the
    execution hash to expire mid-wait.

    Parameters
    ----------
    execution        : ConversationExecution object.
    call_id          : Tool call ID (for event correlation).
    tool_name        : Name of the tool awaiting approval.
    authority        : "mutating" or "destructive".
    arguments        : Raw tool arguments (will be sanitised for preview).
    scope            : "tool" (tool_approval_mode), "policy" (a change to the project's policies.eva,
                       policy_approval_mode), "path" (a protected path) or "risk" (the risk gate, S-12: the call itself looked
                       risky; the note says why) or "delegation" (starting a subagent after the user stopped one in this run;
                       a rejection there does NOT cancel the run). Decides which per-conversation approval an approve records
                       ("path", "risk" and "delegation" record none).
    outcome          : when given, gets ``decision``: "approved" | "rejected" | "timed_out" | "cancelled", for a caller whose
                       message must tell a "no" from no answer.
    timeout_seconds  : Seconds to wait before auto-cancelling.
                       Defaults to TOOL_APPROVAL_TIMEOUT_SECONDS from
                       config/settings.py (env: TOOL_APPROVAL_TIMEOUT_SECONDS,
                       default 3600 s / 1 hour).

    Returns
    -------
    True  – user approved; dispatcher should proceed to execute the tool.
    False – user rejected or timeout; dispatcher should return a PERMISSION
            failure result (execution is already CANCELLED at this point, except for scope "delegation").
    """
    execution_id    = execution.execution_id
    conversation_id = execution.conversation_id
    approval_token  = str(uuid4())
    args_preview    = build_args_preview(arguments, preview_max_len)
    purpose         = purpose_for(execution, tool_name, arguments)

    logger.info(
        "Approval gate: requesting approval",
        extra={
            "execution_id": execution_id,
            "tool_name": tool_name,
            "authority": authority,
            "approval_token": approval_token,
        },
    )

    # Acquire broker client (required for blpop wait).
    client = await redis_execution_registry.connect()
    pending_key = _pending_key(approval_token)
    extended_ttl = timeout_seconds + 120   # keys self-clean after timeout + buffer

    # 1. Register token in the broker so resolve_approval() can validate it.
    await client.setex(pending_key, extended_ttl, "1")

    # 2. Transition execution → AWAITING_APPROVAL.
    _transition_execution(execution, ExecutionStatus.AWAITING_APPROVAL)
    await redis_execution_registry.mark_execution_awaiting_approval(execution_id)

    # 2b. Store the approval token in the execution hash so the /trace
    #     endpoint can return it to the client for approve/reject calls.
    #     This allows polling clients that miss the SSE stream to still
    #     discover and act on the pending approval.
    try:
        await client.hset(
            f"execution:{execution_id}", "pending_approval_token", approval_token
        )
    except Exception as _hset_exc:
        logger.warning(
            "Approval gate: failed to write pending_approval_token to execution hash",
            extra={"execution_id": execution_id, "error": str(_hset_exc)},
        )

    # 2b-ii. What GET /executions/running shows for a run that waits (the token, the tool, the scope, when it expires), so a client
    #     that was closed and opened again can show the full question without waiting for an event. Cleared with the token below.
    expires_at = time.time() + timeout_seconds
    try:
        await client.hset(f"execution:{execution_id}", mapping={
            "pending_approval_tool": tool_name, "pending_approval_scope": scope, "pending_approval_expires_at": str(expires_at),
            "pending_approval_purpose": purpose or "",
        })
    except Exception as _hset_exc:
        logger.warning(
            "Approval gate: failed to write the pending approval details to execution hash",
            extra={"execution_id": execution_id, "error": str(_hset_exc)},
        )

    # 2c. File-based liveness marker (B2-1.7/4.3) -- survives a real process
    #     restart (the broker keys above and the execution's own coroutine
    #     do not), letting boot-time reconciliation detect and cleanly fail
    #     this execution if the process dies while we're waiting below.
    write_gate_marker(
        execution_id=execution_id,
        conversation_id=conversation_id,
        user_id=execution.user_id,
        gate_kind=GATE_KIND_APPROVAL,
        token=approval_token,
        tool_name=tool_name,
        authority=authority,
    )

    # 3. Push SSE event so the client sees it.
    await _push_approval_event_to_stream(
        execution_id=execution_id,
        tool_name=tool_name,
        authority=authority,
        args_preview=args_preview,
        approval_token=approval_token,
        scope=scope,
        note=note,
        expires_at=expires_at,
        purpose=purpose,
    )

    # 3b. Tell the user's event feed too. A chat has an open stream to carry the prompt; a daemon run does not, and a
    #     chat the user has navigated away from does not either, so without this nobody learns a run is waiting.
    await _publish_gate_event(
        execution, "execution.awaiting_approval",
        summary=f"'{tool_name}' is waiting for your approval.",
        tool_name=tool_name, scope=scope, approval_token=approval_token, expires_at=expires_at,
        note=note,          # why it asks (a protected path, a risky call): a client that only watches this feed needs it too
        purpose=purpose,    # what the call is for (the model's words or the plan step), or null
    )

    await _record_gate(execution, {
        "event": "requested", "call_id": call_id, "tool_name": tool_name, "authority": authority,
        "scope": scope, "note": note, "args_preview": args_preview, "approval_token": approval_token, "purpose": purpose,
    })

    # 4. Publish internal observability event.
    event_bus.publish(
        ToolApprovalRequested(
            execution_id=execution_id,
            call_id=call_id,
            tool_name=tool_name,
            authority=authority,
            args_preview=args_preview,
            approval_token=approval_token,
        )
    )

    # 5. Block (cross-process) until the API server pushes a decision or
    #    timeout fires.  blpop returns None on timeout, else [key, value].
    #    A background heartbeat task keeps the execution + pending key TTLs
    #    refreshed so they cannot expire while we wait.
    timed_out = False
    approved  = False

    heartbeat_task = asyncio.create_task(
        _approval_heartbeat(execution_id, pending_key, extended_ttl)
    )

    cancelled_while_waiting = False
    try:
        # Wait in short slices instead of one long blocking pop, so a cancel of the run (POST /cancel, a daemon cancel) ends the
        # wait at once: before, a cancelled run kept waiting for the user's answer until the timeout (up to an hour).
        result = None
        deadline = time.monotonic() + timeout_seconds
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            result = await client.blpop(
                _decision_key(approval_token),
                timeout=max(1, min(int(APPROVAL_CANCEL_POLL_SECONDS), int(left) + 1)),
            )
            if result is not None:
                break
            if await _cancelled_meanwhile(execution, client):
                cancelled_while_waiting = True
                break
        if cancelled_while_waiting:
            pass
        elif result is None:
            timed_out = True
        else:
            # result is a list/tuple: [key_bytes, value_bytes]
            decision_bytes = result[1] if isinstance(result, (list, tuple)) else result
            approved = (decision_bytes == b"1" or decision_bytes == "1")
    except Exception as exc:
        logger.error(
            "Approval gate: error during blpop wait — auto-rejecting",
            exc_info=exc,
            extra={"execution_id": execution_id},
        )
        timed_out = True
    finally:
        # Always cancel the heartbeat task when the gate resolves.
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass

    # 6. Clean up broker keys (best-effort).
    try:
        await client.delete(pending_key)
        await client.delete(_decision_key(approval_token))
        # Clear the pending_approval_token field from the execution hash so
        # subsequent /trace calls no longer surface a stale token.
        await client.hdel(f"execution:{execution_id}", "pending_approval_token", "pending_approval_tool",
                          "pending_approval_scope", "pending_approval_expires_at", "pending_approval_purpose")
    except Exception:
        pass
    delete_gate_marker(execution_id)

    if timed_out:
        approved = False
        logger.warning(
            "Approval gate: timed out waiting for user decision",
            extra={
                "execution_id": execution_id,
                "approval_token": approval_token,
                "timeout_seconds": timeout_seconds,
            },
        )

    await _record_gate(execution, {
        "event": "resolved", "call_id": call_id, "tool_name": tool_name, "scope": scope,
        "approved": approved, "timed_out": timed_out, "cancelled": cancelled_while_waiting, "approval_token": approval_token,
        "authority": authority, "args_preview": args_preview, "note": note,
    })

    # 7. Publish resolution event.
    event_bus.publish(
        ToolApprovalResolved(
            execution_id=execution_id,
            call_id=call_id,
            tool_name=tool_name,
            approved=approved,
            timeout=timed_out,
        )
    )
    decision = "approved" if approved else ("timed_out" if timed_out else ("cancelled" if cancelled_while_waiting else "rejected"))
    if outcome is not None:
        outcome["decision"] = decision
    await _publish_gate_event(
        execution, "execution.approval_resolved",
        summary={
            "approved": f"'{tool_name}' was approved.",
            "rejected": f"'{tool_name}' was rejected.",
            "timed_out": f"'{tool_name}' was not approved in time.",
            "cancelled": f"'{tool_name}' was not run: the run was cancelled while it waited.",
        }[decision],
        tool_name=tool_name, scope=scope, approval_token=approval_token, decision=decision,
    )

    # 8. Transition execution status based on decision.
    if approved:
        # Mark conversation as approved for PER_CONVERSATION mode.
        if scope not in _NOT_REMEMBERED:
            await mark_conversation_approved(conversation_id, scope=scope)

        _transition_execution(execution, ExecutionStatus.RUNNING)
        await redis_execution_registry.mark_execution_resumed(execution_id)

        logger.info(
            "Approval gate: approved — resuming execution",
            extra={"execution_id": execution_id, "tool_name": tool_name},
        )
    elif scope in _CONTINUE_IF_REJECTED and not cancelled_while_waiting:
        # The user already wants this run to go on (they stopped one part of it); saying no here only means "not that".
        if execution.status == ExecutionStatus.AWAITING_APPROVAL:
            _transition_execution(execution, ExecutionStatus.RUNNING)
            await redis_execution_registry.mark_execution_resumed(execution_id)
        logger.info("Approval gate: not allowed — the run carries on", extra={"execution_id": execution_id, "tool_name": tool_name})
    else:
        cancel_reason = "approval_timeout" if timed_out else ("user" if cancelled_while_waiting else "user_rejected_tool")
        # Kept on the execution as well as in the broker: whoever runs the agent (a daemon's runner) reads it when the
        # engine stops quietly, to say why; the dispatcher reads it to tell a timeout, a rejection and a cancel apart.
        execution.cancel_reason = cancel_reason
        execution.cancel_detail = tool_name
        if timed_out:
            from core.execution.gate_wait import note_approval_timeout  # noqa: PLC0415
            await note_approval_timeout(execution, tool_name)         # before the status: a reader of "cancelled" finds why

        # a cancel that ended the wait has already marked the run cancelled (in the broker, and possibly in memory)
        if execution.status not in (ExecutionStatus.CANCELLED, ExecutionStatus.ABORTED):
            _transition_execution(execution, ExecutionStatus.CANCELLED)

        # Set the in-process cancellation token immediately so that
        # AgentEngine._check_cancelled() terminates the ReAct loop on
        # the very next iteration — before it makes another LLM round-trip
        # to "explain" the rejection.  Without this the agent engine would
        # only stop when runner.py's 2-second broker poll fires.
        if hasattr(execution, "cancel_token") and execution.cancel_token is not None:
            execution.cancel_token.cancelled = True

        await redis_execution_registry.mark_execution_cancelled(
            execution_id,
            reason=cancel_reason,
        )

        logger.info(
            "Approval gate: rejected — execution cancelled",
            extra={
                "execution_id": execution_id,
                "tool_name": tool_name,
                "reason": cancel_reason,
            },
        )

    return approved
