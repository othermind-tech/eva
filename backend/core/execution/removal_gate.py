# core/execution/removal_gate.py
"""
The removal card (P-29, 2026-12-07): the model asks to remove children whose work is done, and the run waits for the user's answer.

Built the way the question gate is (core/execution/question_gate.py, UX-03): the run pauses (status ``awaiting_input``), the card reaches the
chat stream (``removal_required``), the app-wide feed (``execution.awaiting_removal``) and ``GET /executions/running`` (``removal_token``,
``removal_plan``); the answer comes through ``POST /executions/{id}/removal``. Unlike a tool approval it is **asked in every approval mode**
(auto included: removing chats is not a routine call), and **declining or no answer does not end the run** (the model is told). Stop ends
the wait. On approval the removal itself runs here, inside the run, after everything is checked again (core/children.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, Iterable, List, Optional
from uuid import uuid4

import config.settings as _settings
from core.execution.gate_markers import GATE_KIND_REMOVAL, delete_gate_marker, write_gate_marker
from core.execution.models import ExecutionStatus
from core.execution.redis_registry import redis_execution_registry
from core.execution.state_machine import ExecutionStateMachine

logger = logging.getLogger(__name__)

OUTCOMES = ("removed", "declined", "timed_out", "cancelled")
_ENDED = ("cancelled", "aborted", "failed", "completed")
_HASH_FIELDS = ("pending_removal_token", "pending_removal_json", "pending_removal_expires_at", "pending_removal_call_id")


class RemovalError(ValueError):
    """An answer that does not fit the plan; the message says what is wrong."""


def _pending_key(token: str) -> str:
    return f"removal_pending:{token}"


def _answer_key(token: str) -> str:
    return f"removal_answer:{token}"


def check_answer(plan: Dict[str, Any], approve: bool, remove_set_up: Optional[Iterable[str]], keep_chats: Optional[Iterable[str]],
                 delete_attachment_ids: Optional[Iterable[str]]) -> Dict[str, Any]:
    """The user's answer, checked against the plan they were shown. Raises RemovalError naming an id that is not in it."""
    if not approve:
        return {"approve": False, "remove_set_up": [], "keep_chats": [], "delete_attachment_ids": []}
    out: Dict[str, Any] = {"approve": True}
    for name, given, known in (("remove_set_up", remove_set_up, {i["id"] for i in plan.get("set_up") or []}),
                               ("keep_chats", keep_chats, {c["id"] for c in plan.get("chats") or []}),
                               ("delete_attachment_ids", delete_attachment_ids, {f["attachment_id"] for f in plan.get("library_files") or []})):
        values = [str(v) for v in (given or [])]
        bad = [v for v in values if v not in known]
        if bad:
            raise RemovalError(f"'{name}' has ids that are not in the plan: {', '.join(bad[:5])}")
        out[name] = list(dict.fromkeys(values))
    return out


async def _heartbeat(execution_id: str, pending_key: str, extended_ttl: int) -> None:
    client = await redis_execution_registry.connect()
    while True:
        await asyncio.sleep(_settings.APPROVAL_HEARTBEAT_INTERVAL_SECONDS)
        try:
            await client.expire(f"execution:{execution_id}", extended_ttl)
            await client.expire(pending_key, extended_ttl)
        except Exception:  # noqa: BLE001
            pass


async def gate_removal(execution: Any, plan: Dict[str, Any], *, call_id: Optional[str] = None,
                       timeout_seconds: Optional[int] = None) -> Dict[str, Any]:
    """
    Show the plan and wait. Returns {"outcome": removed | declined | timed_out | cancelled, "results": {...} | None}. On approval the
    removal is applied (core.children.apply) before this returns. The run is back to RUNNING afterwards, except after a Stop.
    """
    from core import children  # noqa: PLC0415
    timeout = int(timeout_seconds if timeout_seconds is not None else _settings.QUESTION_TIMEOUT_SECONDS)
    execution_id = getattr(execution, "execution_id", "") or ""
    token = str(uuid4())
    extended_ttl = timeout + 120
    expires_at = time.time() + timeout

    client = await redis_execution_registry.connect()
    pending_key = _pending_key(token)
    await client.setex(pending_key, extended_ttl, "1")
    try:
        await client.hset(f"execution:{execution_id}", mapping={
            "pending_removal_token": token, "pending_removal_json": json.dumps(plan, ensure_ascii=False, default=str),
            "pending_removal_expires_at": str(expires_at), "pending_removal_call_id": call_id or "",
        })
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Removal] could not write the pending plan to the execution hash: %s", exc)

    moved = False
    try:
        ExecutionStateMachine.assert_transition_allowed(execution_id, execution.status, ExecutionStatus.AWAITING_INPUT)
        execution.status = ExecutionStatus.AWAITING_INPUT
        await redis_execution_registry.mark_execution_awaiting_input(execution_id)
        moved = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Removal] run %s could not be moved to awaiting_input (%s); it waits anyway", execution_id, exc)
    write_gate_marker(execution_id=execution_id, conversation_id=execution.conversation_id, user_id=execution.user_id,
                      gate_kind=GATE_KIND_REMOVAL, token=token)

    from core.broker import local_broker as _broker  # noqa: PLC0415
    from core.record.context import record_event  # noqa: PLC0415
    from core.tools.approval import _publish_gate_event  # noqa: PLC0415
    from core.execution.gate_wait import wait_for_decision  # noqa: PLC0415

    buffer = _broker.get_shadow_buffer(execution_id)
    heartbeat: Optional[asyncio.Task] = None
    outcome, answer, results = "timed_out", None, None
    task_cancelled = False
    try:
        await buffer.append({"type": "removal_required", "execution_id": execution_id, "removal_token": token, "call_id": call_id,
                             "plan": plan, "expires_at": expires_at})
        n = (plan.get("totals") or {}).get("chats", 0)
        await _publish_gate_event(execution, "execution.awaiting_removal",
                                  summary=f"EVA asks to remove {n} finished chat{'s' if n != 1 else ''}.",
                                  removal_token=token, plan=plan, expires_at=expires_at)
        await record_event(execution, "gate", {"gate": "removal", "event": "requested", "call_id": call_id,
                                               "plan_summary": plan.get("totals"), "reason": plan.get("reason")})
        heartbeat = asyncio.create_task(_heartbeat(execution_id, pending_key, extended_ttl))
        result, cancelled = await wait_for_decision(execution, client, _answer_key(token), timeout)
        if cancelled:
            outcome = "cancelled"
        elif result is not None:
            raw = result[1] if isinstance(result, (list, tuple)) else result
            answer = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
            outcome = "removed" if answer.get("approve") else "declined"
    except asyncio.CancelledError:
        outcome, task_cancelled = "cancelled", True        # a Stop cancels the tool's own task: do the bookkeeping, then let it go on
    except Exception as exc:  # noqa: BLE001
        logger.error("[Removal] error while waiting for the answer; treating it as unanswered: %s", exc, exc_info=exc)
        outcome = "timed_out"
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass

    try:
        await client.delete(pending_key)
        await client.delete(_answer_key(token))
        await client.hdel(f"execution:{execution_id}", *_HASH_FIELDS)
    except Exception:  # noqa: BLE001
        pass
    delete_gate_marker(execution_id)

    if outcome == "removed" and answer is not None and not task_cancelled:
        try:
            results = await children.apply(execution.user_id, execution.conversation_id, plan,
                                           remove_set_up=answer.get("remove_set_up") or [], keep_chats=answer.get("keep_chats") or [],
                                           delete_attachment_ids=answer.get("delete_attachment_ids") or [])
        except Exception as exc:  # noqa: BLE001 -- the run goes on; the model is told it did not happen
            logger.error("[Removal] the removal failed: %s", exc, exc_info=exc)
            outcome, results = "declined", {"error": f"the removal could not be done ({type(exc).__name__})"}

    await record_event(execution, "gate", {"gate": "removal", "event": "resolved", "call_id": call_id, "outcome": outcome,
                                           "summary": children.summary_line(plan, results, outcome), "results": results,
                                           "plan_summary": plan.get("totals")})
    await buffer.append({"type": "removal_resolved", "execution_id": execution_id, "removal_token": token, "outcome": outcome,
                         "results": results})
    await _publish_gate_event(
        execution, "execution.removal_resolved",
        summary={"removed": "The finished chats were removed.", "declined": "The removal was declined.",
                 "timed_out": "Nobody answered the removal in time.", "cancelled": "The run was stopped while it asked to remove chats."}[outcome],
        removal_token=token, outcome=outcome)

    if moved and (outcome == "cancelled" or execution.status == ExecutionStatus.AWAITING_INPUT):
        execution.status = ExecutionStatus.RUNNING
        if outcome != "cancelled":
            try:
                await redis_execution_registry.mark_execution_resumed(execution_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Removal] could not put the broker status back to running: %s", exc)
    if outcome == "cancelled":
        execution.cancel_token.cancelled = True
    if task_cancelled:
        raise asyncio.CancelledError()
    return {"outcome": outcome, "results": results}


async def resolve_removal(execution_id: str, token: str, *, approve: bool, remove_set_up: Optional[Iterable[str]] = None,
                          keep_chats: Optional[Iterable[str]] = None, delete_attachment_ids: Optional[Iterable[str]] = None) -> bool:
    """The user's answer reaches the waiting run. False: unknown, answered, timed out or stopped. RemovalError: it does not fit the plan."""
    client = await redis_execution_registry.connect()
    data = await client.hgetall(f"execution:{execution_id}") or {}
    if data.get("pending_removal_token") != token or not await client.exists(_pending_key(token)):
        return False
    if data.get("status") in _ENDED:
        return False
    try:
        plan = json.loads(data.get("pending_removal_json") or "{}")
    except ValueError:
        plan = {}
    clean = check_answer(plan, approve, remove_set_up, keep_chats, delete_attachment_ids)
    await client.rpush(_answer_key(token), json.dumps(clean, ensure_ascii=False))
    await client.expire(_answer_key(token), 120)
    await client.delete(_pending_key(token))
    logger.info("[Removal] answered", extra={"execution_id": execution_id, "approve": clean["approve"]})
    return True
